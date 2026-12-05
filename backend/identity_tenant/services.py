"""Identity & Tenant services for accounts, authentication, quotas, and the patient registry."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import hmac
import json
import re
from secrets import token_bytes, token_urlsafe
from typing import Protocol

import pyotp
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError
from django.utils import timezone
from django.utils.crypto import salted_hmac

from backend.access_control.permissions import STAFF, Permission
from backend.access_control.services import AccessService
from backend.audit.services import AuditService
from backend.aura_health_hub.errors import ServiceError
from backend.patient_management.services import IPatientManagement, PatientService
from .models import TenantType
from .repositories import (
    MfaCredentialRepository, PatientRegistryRepository, RateLimitRepository, SessionRepository, TenantRepository,
    UserAccountRepository, atomic_sql,
)


_DUPLICATE_REVIEW_SALT = "aura.patient.duplicate-review"
_DUPLICATE_REVIEW_MAX_AGE = 600


def _reviewed_candidates(token, binding):
    """Validate a review token and recover the fingerprint of its candidates."""
    try:
        scope, fingerprint = signing.loads(token, salt=_DUPLICATE_REVIEW_SALT, max_age=_DUPLICATE_REVIEW_MAX_AGE)
    except signing.SignatureExpired as exc:
        raise ServiceError("EXPIRED_DUPLICATE_REVIEW_TOKEN", "The duplicate review has expired.") from exc
    except (signing.BadSignature, TypeError, ValueError) as exc:
        raise ServiceError("INVALID_DUPLICATE_REVIEW_TOKEN", "Invalid duplicate review token.") from exc
    if scope != binding or not isinstance(fingerprint, str):
        raise ServiceError("INVALID_DUPLICATE_REVIEW_TOKEN", "Invalid duplicate review token.")
    return fingerprint


def _policy(name):
    """Read a required positive deployment policy value."""
    try:
        value = int(settings.AURA_AUTH_POLICY[name])
        if value > 0:
            return value
    except (KeyError, TypeError, ValueError):
        pass
    raise ServiceError("SERVICE_UNAVAILABLE", "Authentication policy is unavailable.")


def _token_hash(token):
    """Hash bearer tokens before persistence or lookup."""
    return sha256(token.encode("utf-8")).hexdigest()


def _cipher():
    """Load the deployment's separate AES-256 MFA key."""
    try:
        key = bytes.fromhex(settings.AURA_MFA_KEY)
        if len(key) == 32:
            return AESGCM(key)
    except (TypeError, ValueError):
        pass
    raise ServiceError("SERVICE_UNAVAILABLE", "MFA encryption is unavailable.")


def _email(value):
    """Validate an account's email before writing or looking up the normalized address."""
    try:
        value = value.strip().lower()
        validate_email(value)
    except (AttributeError, ValidationError) as exc:
        raise ServiceError("VALIDATION_FAILED", "Enter a valid email.", ["email"]) from exc
    return value


def _password_hash(password):
    """Use Django's salted PBKDF2 hasher after checking the submitted password."""
    if not isinstance(password, str) or not password or len(password) > 4096:
        raise ServiceError("VALIDATION_FAILED", "Enter a valid password.", ["password"])
    return make_password(password)


class RequestLimits:
    """Apply the configured fixed-window quotas for login, MFA, and search."""

    def __init__(self, *, using=DEFAULT_DB_ALIAS):
        """Use the configured shared counter store."""
        self.using = using
        self.repository = RateLimitRepository(using=using)

    def consume(self, scope, subject):
        """Advance the current fixed window or report seconds until it resets."""
        try:
            count, seconds = map(int, settings.AURA_RATE_LIMITS[scope])
            if count < 1 or seconds < 1:
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Rate limit policy is unavailable.") from exc

        at = int(timezone.now().timestamp())
        window_end = (at // seconds + 1) * seconds
        key = salted_hmac("aura.request-quota." + scope, str(subject), algorithm="sha256").hexdigest()
        blocked_until = self.repository.increment(key, window_end, count)
        if blocked_until is not None:
            raise ServiceError("RATE_LIMITED", "Too many requests.", retry_after=blocked_until - at)


class IAuth(Protocol):
    """Authentication, MFA enrollment, and session management boundary."""

    def login(self, email, password, ip):
        """Verify password credentials and issue a session."""
        ...

    def authenticate(self, token, *, allow_pending=False):
        """Resolve the current principal and session from a bearer token."""
        ...

    def enroll_mfa(self, actor, ip):
        """Enroll an encrypted TOTP credential."""
        ...

    def verify_mfa(self, actor, code, ip):
        """Activate a limited MFA session with a valid unused code."""
        ...

    def logout(self, actor):
        """Revoke the current session."""
        ...

    def list_sessions(self, actor):
        """List active sessions for the caller."""
        ...

    def current_user(self, actor):
        """Return the caller's public identity and assigned roles."""
        ...


class IAccounts(Protocol):
    """Tenant, user, and relational registry boundary."""

    def list_tenants(self, actor):
        """List tenants for the system administrator."""
        ...

    def create_tenant(self, actor, data, ip):
        """Create the facility with its own policy."""
        ...

    def update_tenant(self, actor, public_uuid, data, ip):
        """Change tenant policies or lifecycle status."""
        ...

    def list_users(self, actor):
        """List accounts in the administrator's authorized scope."""
        ...

    def create_user(self, actor, data, ip):
        """Create a staff account with its role assignments."""
        ...

    def update_user(self, actor, public_uuid, data, ip):
        """Update or deactivate a scoped account."""
        ...

    def register_patient(self, actor, retry_key, fields, identifiers, ip, *, review_token=None):
        """Register a national-index patient with stable identity across retries."""
        ...

    def add_identifier(self, actor, public_uuid, id_type, id_value, ip):
        """Add an identifier and synchronize the index."""
        ...

    def provision_patient_account(self, actor, public_uuid, data, ip):
        """Link credentials and the Patient role to a patient."""
        ...

    def reconcile_pending_patients(self):
        """Retry graph confirmation for previously accepted registry writes."""
        ...


class AccountService(IAuth, IAccounts):
    """Identity & Tenant boundary, including the relational patient registry."""

    def __init__(self, *, using=DEFAULT_DB_ALIAS, patient_management: IPatientManagement | None = None):
        """Bind the repositories and collaborating services to the configured SQL alias."""
        self.using = using
        self.users = UserAccountRepository(using=using)
        self.tenants = TenantRepository(using=using)
        self.credentials = MfaCredentialRepository(using=using)
        self.sessions = SessionRepository(using=using)
        self.registry = PatientRegistryRepository(using=using)
        self.roles = AccessService(using=using)
        self.audit = AuditService(using=using)
        self.patient_management = patient_management if patient_management is not None else PatientService()

    def login(self, email, password, ip):
        """Verify credentials, commit failure counters, and issue an opaque bearer token."""
        submitted_email = email.strip().lower()
        account = self.users.find_by_email(submitted_email)
        failure = None
        with atomic_sql(self.using):
            user = self.users.lock_user(account.pk) if account else None
            at = timezone.now()
            locked = user and user.locked_until and user.locked_until > at
            # Unknown or unusable accounts still perform password-hash work.
            eligible = self._enabled(user) and user.email.lower() == submitted_email and not locked
            password_valid = check_password(password, user.password_hash) if eligible else False
            if not eligible:
                make_password(password)
            if not password_valid:
                failure = self._failed(user, at, ip, "INVALID_CREDENTIALS", "Invalid email or password.")
            else:
                actor = self.roles.principal(user, mfa_pending=False)
                pending = bool(
                    actor.roles & STAFF or any(
                        credential.status in ("Active", "Pending")
                        for credential in self.credentials.list_credentials(user.pk)
                    )
                )
                token = token_urlsafe(32)
                expires = at + self._timeout(user)
                self.sessions.create_session(
                    user_id=user.pk, token_hash=_token_hash(token), issued_at=at, last_activity_at=at,
                    expires_at=expires, mfa_pending=pending,
                )
                if not pending:
                    self.users.clear_failed_attempts(user.pk)
                    self.audit.record("LOGIN_SUCCESS", "User", user.public_uuid, ip, user=user)
        if failure:
            raise failure
        return {"token": token, "mfa_required": pending, "expires_at": expires}

    def authenticate(self, token, *, allow_pending=False):
        """Validate the bearer token and extend only a fully active session."""
        digest = _token_hash(token)
        session = self.sessions.get_session(digest)
        if not session:
            raise ServiceError("TOKEN_INVALID", "Invalid session token.")
        with atomic_sql(self.using):
            user = self.users.lock_user(session.user_id)
            at = timezone.now()
            session = self._checked_session(digest, at)
            if not self._enabled(user):
                raise ServiceError("TOKEN_INVALID", "Invalid session token.")
            actor = self.roles.principal(
                user, mfa_pending=session.mfa_pending, token_hash=digest, session_id=session.pk,
            )
            self.roles.require(actor, allow_pending=allow_pending)
            if not actor.mfa_pending and not self.sessions.update_activity(
                user.pk, session.pk, at=at, expires_at=at + self._timeout(user),
            ):
                raise ServiceError("TOKEN_INVALID", "Invalid session token.")
            return actor

    def enroll_mfa(self, actor, ip):
        """Create an encrypted pending TOTP credential that must be verified before use."""
        self.roles.require_permission(actor, Permission.ENROLL_MFA)
        with atomic_sql(self.using):
            user = self.users.lock_user(actor.user.pk)
            session = self._checked_session(actor.token_hash, timezone.now())
            if not self._enabled(user):
                raise ServiceError("TOKEN_INVALID", "Invalid session token.")
            if self.credentials.list_credentials(user.pk, status="Active"):
                raise ServiceError("ALREADY_EXISTS", "MFA is already enrolled.")
            # Pending staff sessions may enroll once. Any subsequent enrollment uses a new secret.
            for previous in self.credentials.list_credentials(user.pk, status="Pending"):
                self.credentials.update_status(user.pk, previous.pk, status="Revoked")
            secret = pyotp.random_base32()
            nonce = token_bytes(12)
            encrypted = _cipher().encrypt(nonce, secret.encode(), user.public_uuid.bytes)
            self.credentials.create_credential(
                user_id=user.pk, credential_type="TOTP", secret_encrypted=(nonce + encrypted).hex(), status="Pending",
            )
            self.sessions.mark_mfa_pending(user.pk, session.pk)
            self.sessions.revoke_user_sessions(
                user.pk, at=timezone.now(), reason="MFA enrollment", keep_session_id=session.pk,
            )
            self.audit.record("MFA_ENROLLED", "User", user.public_uuid, ip, user=user)
            return {"secret": secret, "provisioning_uri": pyotp.TOTP(secret).provisioning_uri(
                name=user.email, issuer_name="AURA Health Hub",
            )}

    def verify_mfa(self, actor, code, ip):
        """Consume one TOTP step and rotate the limited session in the same transaction."""
        failure = None
        with atomic_sql(self.using):
            user = self.users.lock_user(actor.user.pk)
            at = timezone.now()
            session = self._checked_session(actor.token_hash, at)
            if not self._enabled(user):
                raise ServiceError("TOKEN_INVALID", "Invalid MFA session.")
            # The session may have changed between bearer authentication and this transaction.
            self.roles.require_permission(replace(actor, mfa_pending=session.mfa_pending), Permission.VERIFY_MFA)
            credential = next(iter(
                self.credentials.list_credentials(user.pk, status="Active")
                or self.credentials.list_credentials(user.pk, status="Pending")
            ), None)
            verified = False
            if credential and credential.type == "TOTP" and not (user.locked_until and user.locked_until > at):
                try:
                    encrypted = bytes.fromhex(credential.secret_encrypted)
                    secret = _cipher().decrypt(encrypted[:12], encrypted[12:], user.public_uuid.bytes).decode()
                except (InvalidTag, ValueError) as exc:
                    raise ServiceError("SERVICE_UNAVAILABLE", "MFA verification is unavailable.") from exc
                totp = pyotp.TOTP(secret)
                if re.fullmatch(r"[0-9]{6}", code) and totp.verify(code, for_time=at):
                    verified = self.credentials.consume_step(credential, totp.timecode(at))
            if not verified:
                failure = self._failed(user, at, ip, "MFA_CODE_INVALID", "Invalid MFA code.")
            else:
                token = token_urlsafe(32)
                expires = at + self._timeout(user)
                if not self.sessions.activate(user.pk, actor.token_hash, _token_hash(token), at=at, expires_at=expires):
                    raise ServiceError("TOKEN_INVALID", "Invalid MFA session.")
                self.users.clear_failed_attempts(user.pk)
                self.audit.record("LOGIN_SUCCESS", "User", user.public_uuid, ip, user=user)
        if failure:
            raise failure
        return {"token": token, "mfa_required": False, "expires_at": expires}

    def logout(self, actor):
        """Revoke the caller's current active or limited session."""
        self.roles.require_permission(actor, Permission.LOGOUT)
        self.sessions.revoke_session(actor.user.pk, actor.session_id, at=timezone.now(), reason="Logout")

    def list_sessions(self, actor):
        """List unexpired, fully authenticated sessions owned by the caller."""
        self.roles.require_permission(actor, Permission.LIST_SESSIONS)
        return [session for session in self.sessions.list_active_sessions(actor.user.pk, at=timezone.now())
                if not session.mfa_pending]

    def current_user(self, actor):
        """Build the public identity from the authenticated account and its loaded relations."""
        self.roles.require(actor)
        user = actor.user
        tenant = user.tenant
        patient = user.patient
        return {
            "public_uuid": user.public_uuid,
            "full_name": user.full_name,
            "tenant_uuid": tenant.public_uuid if tenant else None,
            "tenant_name": tenant.name if tenant else None,
            "tenant_type": tenant.tenant_type if tenant else None,
            "patient_uuid": patient.public_uuid if patient else None,
            "roles": sorted(actor.roles),
        }

    def _checked_session(self, digest, at):
        """Read a current session while the caller holds its user's row lock."""
        session = self.sessions.get_session(digest)
        if not session or session.revoked_at:
            raise ServiceError("TOKEN_INVALID", "Invalid session token.")
        if session.expires_at <= at:
            raise ServiceError("SESSION_EXPIRED", "The session has expired.")
        return session

    def _enabled(self, user):
        """Recheck suspension and deactivation before use of any established session."""
        return user is not None and user.status == "Active" and (
            not user.tenant_id or user.tenant.status == "Active"
        )

    def _timeout(self, user):
        """Apply the facility timeout or the configured timeout for a global account."""
        return timedelta(minutes=user.tenant.session_timeout_min if user.tenant_id else _policy("session_timeout_min"))

    def _failed(self, user, at, ip, code, message):
        """Record a failed factor and start a lock when the configured threshold is reached."""
        if user is not None and user.locked_until and user.locked_until > at:
            code, message = "ACCOUNT_LOCKED", "Account is temporarily locked."
        elif self._enabled(user):
            if user.locked_until:
                self.users.clear_failed_attempts(user.pk)
            attempts = self.users.record_failed_attempt(user.pk)
            limit = user.tenant.max_failed_attempts if user.tenant_id else _policy("max_failed_attempts")
            if attempts >= limit:
                self.users.set_locked_until(user.pk, at + timedelta(seconds=_policy("lockout_seconds")))
                code, message = "ACCOUNT_LOCKED", "Account is temporarily locked."
        self.audit.record("LOGIN_FAILED", "User", user.public_uuid if user else "", ip, user=user, outcome="Failure")
        return ServiceError(code, message)

    def list_tenants(self, actor):
        """List facilities only for the System Administrator role."""
        self.roles.require_permission(actor, Permission.MANAGE_TENANTS)
        return self.tenants.list_tenants()

    def create_tenant(self, actor, data, ip):
        """Create an active tenant and record the event in the same SQL transaction."""
        self.roles.require_permission(actor, Permission.MANAGE_TENANTS)
        self._validate_tenant(data)
        with atomic_sql(self.using):
            tenant = self.tenants.create_tenant(status="Active", **data)
            self.audit.record("TENANT_CREATED", "Tenant", tenant.public_uuid, ip, user=actor.user)
        return tenant

    def update_tenant(self, actor, public_uuid, data, ip):
        """Apply policy changes and revoke tenant sessions when access is stopped."""
        self.roles.require_permission(actor, Permission.MANAGE_TENANTS)
        self._validate_tenant(data)
        status = data.get("status")
        if status and status not in ("Suspended", "Archived"):
            raise ServiceError("VALIDATION_FAILED", "Invalid tenant status.", ["status"])
        with atomic_sql(self.using):
            if not self.tenants.update_tenant(public_uuid, **data):
                raise ServiceError("NOT_FOUND", "Tenant not found.")
            tenant = self.tenants.get_tenant(public_uuid)
            if status:
                self.sessions.revoke_tenant_sessions(tenant.pk, at=timezone.now(), reason=status)
                self.audit.record("TENANT_" + status.upper(), "Tenant", public_uuid, ip, user=actor.user)
        return tenant

    def _validate_tenant(self, data):
        """Validate type, thresholds, and documented lifecycle values."""
        if "name" in data and not data["name"].strip():
            raise ServiceError("VALIDATION_FAILED", "Tenant name is required.", ["name"])
        if "tenant_type" in data and data["tenant_type"] not in TenantType.values:
            raise ServiceError("VALIDATION_FAILED", "Invalid tenant type.", ["tenant_type"])
        for field in ("session_timeout_min", "max_failed_attempts"):
            if field in data and (type(data[field]) is not int or not 0 < data[field] <= 2147483647):
                raise ServiceError("VALIDATION_FAILED", "Tenant thresholds must be positive integers.", [field])

    def list_users(self, actor):
        """Return only the account types the administrator can manage in scope."""
        tenant_id, role_scope = self.roles.staff_account_scope(actor)
        return self.users.list_users(tenant_id=tenant_id, role_scope=role_scope)

    def create_user(self, actor, data, ip):
        """Create a staff account and its authorized assignments atomically."""
        scope, role_scope = self.roles.staff_account_scope(actor)
        tenant_uuid = data.get("tenant_uuid")
        tenant = self.tenants.get_tenant(tenant_uuid) if tenant_uuid else None
        if tenant_uuid and (not tenant or (scope is not None and scope != tenant.pk)):
            raise ServiceError("NOT_FOUND", "Tenant not found.")
        tenant_id = scope if scope is not None else tenant.pk if tenant else None
        role_ids = self.roles.validate_staff_roles(data["role_ids"], tenant_id=tenant_id, role_scope=role_scope)
        email = _email(data["email"])
        password_hash = _password_hash(data["password"])
        try:
            with atomic_sql(self.using):
                user = self.users.create_user(
                    tenant_id=tenant_id, email=email, password_hash=password_hash, status="Active",
                    full_name=data.get("full_name"),
                )
                self.roles.assign_staff_roles(user.pk, role_ids)
                self.audit.record("USER_CREATED", "User", user.public_uuid, ip, user=actor.user)
        except IntegrityError as exc:
            raise ServiceError("ALREADY_EXISTS", "Account already exists.") from exc
        return user

    def update_user(self, actor, public_uuid, data, ip):
        """Update a scoped account and revoke its sessions when deactivated."""
        scope, role_scope = self.roles.staff_account_scope(actor)
        changes = dict(data)
        if "email" in changes:
            changes["email"] = _email(changes["email"])
        if "status" in changes and changes["status"] != "Inactive":
            raise ServiceError("VALIDATION_FAILED", "Invalid account status.", ["status"])
        try:
            with atomic_sql(self.using):
                if not self.users.update_user(public_uuid, tenant_id=scope, role_scope=role_scope, **changes):
                    raise ServiceError("NOT_FOUND", "Account not found.")
                user = self.users.get_user(public_uuid, tenant_id=scope, role_scope=role_scope)
                if changes.get("status") == "Inactive":
                    self.sessions.revoke_user_sessions(user.pk, at=timezone.now(), reason="Inactive")
                    self.audit.record("USER_DEACTIVATED", "User", public_uuid, ip, user=actor.user)
        except IntegrityError as exc:
            raise ServiceError("ALREADY_EXISTS", "Account already exists.") from exc
        return user

    def register_patient(self, actor, retry_key, fields, identifiers, ip, *, review_token=None):
        """Reserve the original request once and resume whichever revision needs confirmation."""
        self.roles.require_permission(actor, Permission.REGISTER_PATIENT)
        tenant_id = self.roles.facility(actor)
        identifiers = tuple(identifiers)
        if len(set(identifiers)) != len(identifiers):
            raise ServiceError("VALIDATION_FAILED", "Patient identifiers must be distinct.", ["identifiers"])
        if fields["date_of_birth"] > timezone.localdate():
            raise ServiceError("VALIDATION_FAILED", "Date of birth cannot be in the future.", ["date_of_birth"])
        canonical = json.dumps([fields, sorted(identifiers)], sort_keys=True, default=str, ensure_ascii=False)
        digest = salted_hmac("aura.registration", canonical, algorithm="sha256").hexdigest()
        user_id = actor.user.pk
        patient = self.registry.find_registration(tenant_id, user_id, retry_key)
        if patient is None:
            scope = json.dumps([tenant_id, user_id, str(retry_key), digest])
            binding = salted_hmac(_DUPLICATE_REVIEW_SALT, scope, algorithm="sha256").hexdigest()
            reviewed = _reviewed_candidates(review_token, binding) if review_token is not None else None
            duplicates = self.patient_management.probable_duplicates(fields, identifiers)
            # A concurrent exact retry may have populated the graph while the lookup ran.
            patient = self.registry.find_registration(tenant_id, user_id, retry_key)
            if patient is None:
                self._check_duplicate_review(duplicates, identifiers, actor, ip, binding, reviewed)
                try:
                    with atomic_sql(self.using):
                        patient = self.registry.reserve_patient(
                            tenant_id=tenant_id, user_id=user_id, registration_key=retry_key,
                            registration_request_hash=digest, identifiers=identifiers, **fields,
                        )
                        if reviewed is not None:
                            self.audit.record(
                                "PATIENT_DUPLICATE_REVIEW_CONFIRMED", "Patient", patient.public_uuid, ip,
                                user=actor.user,
                            )
                except IntegrityError:
                    patient = self.registry.find_registration(tenant_id, user_id, retry_key)
                    if patient is None:
                        duplicates = self.patient_management.probable_duplicates(fields, identifiers)
                        if duplicates:
                            self._reject_duplicate_patients(duplicates, actor, ip)
                        raise ServiceError("IDENTIFIER_EXISTS", "A patient identifier is already reserved.")
        if not hmac.compare_digest(patient.registration_request_hash, digest):
            raise ServiceError("ALREADY_EXISTS", "Registration key was used with different data.")
        if patient.graph_synced_revision >= 1:
            return patient.public_uuid
        return self._sync_patient(patient.public_uuid, ip)

    def add_identifier(self, actor, public_uuid, id_type, id_value, ip):
        """Reserve a unique identifier and acknowledge it only after graph confirmation."""
        self.roles.require_permission(actor, Permission.ADD_PATIENT_IDENTIFIER)
        self.roles.facility(actor)
        if not self.registry.get_patient(public_uuid):
            raise ServiceError("NOT_FOUND", "Patient not found.")
        try:
            with atomic_sql(self.using):
                identifier, created = self.registry.add_identifier(public_uuid, id_type, id_value)
                if created:
                    self.audit.record("PATIENT_IDENTIFIER_ADDED", "Patient", public_uuid, ip, user=actor.user)
        except IntegrityError as exc:
            raise ServiceError("IDENTIFIER_EXISTS", "A patient identifier is already reserved.") from exc
        self._sync_patient(public_uuid, ip)
        return identifier

    def provision_patient_account(self, actor, public_uuid, data, ip):
        """Link one account to a confirmed patient and assign the Patient role atomically."""
        scope = self.roles.admin_scope(actor, Permission.PROVISION_PATIENT_ACCOUNT)
        patient = self.registry.get_patient(public_uuid)
        if not patient or (scope is not None and patient.created_by_tenant_id != scope):
            raise ServiceError("NOT_FOUND", "Patient not found.")
        if patient.graph_synced_revision < 1:
            raise ServiceError("SERVICE_UNAVAILABLE", "Patient synchronization is unavailable.")
        email = _email(data["email"])
        password_hash = _password_hash(data["password"])
        try:
            with atomic_sql(self.using):
                user = self.users.create_patient_account(
                    public_uuid, tenant_id=patient.created_by_tenant_id, email=email, password_hash=password_hash,
                    status="Active", full_name=patient.full_name,
                )
                self.roles.assign_patient_role(user.pk)
                self.audit.record("PATIENT_ACCOUNT_CREATED", "Patient", public_uuid, ip, user=actor.user)
        except IntegrityError as exc:
            raise ServiceError("ALREADY_EXISTS", "Account already exists.") from exc
        return user

    def reconcile_pending_patients(self):
        """Retry each outstanding graph revision once and report any still pending."""
        pending = self.registry.pending_patient_uuids()
        failed = 0
        for public_uuid in pending:
            try:
                self._sync_patient(public_uuid, "")
            except ServiceError as exc:
                if exc.code != "SERVICE_UNAVAILABLE":
                    raise
                failed += 1
        return len(pending) - failed, failed

    def _check_duplicate_review(self, candidates, identifiers, actor, ip, binding, reviewed):
        """Require current candidate approval without allowing reuse of any reserved identifier."""
        if not candidates:
            if reviewed is not None:
                raise ServiceError("DUPLICATE_REVIEW_CHANGED", "The duplicate review results have changed.")
            return
        if any(self.registry.find_identifier(kind, value) for kind, value in identifiers):
            self._reject_duplicate_patients(candidates, actor, ip)
        snapshot = sorted((str(item["public_uuid"]), item["projection_revision"]) for item in candidates)
        fingerprint = sha256(json.dumps(snapshot).encode()).hexdigest()
        if reviewed != fingerprint:
            token = signing.dumps([binding, fingerprint], salt=_DUPLICATE_REVIEW_SALT)
            self._reject_duplicate_patients(candidates, actor, ip, review_token=token)

    def _reject_duplicate_patients(self, candidates, actor, ip, *, review_token=None):
        """Audit each candidate disclosed in the registration conflict response."""
        with atomic_sql(self.using):
            for patient in candidates:
                self.audit.record("VIEW_PATIENT", "Patient", patient["public_uuid"], ip, user=actor.user)
        raise ServiceError("DUPLICATE_PATIENT", "Probable duplicate found.", candidates,
                           duplicate_review_token=review_token)

    def _sync_patient(self, public_uuid, ip):
        """Confirm a committed SQL snapshot after the graph acknowledges its revision."""
        try:
            patient = self.registry.get_patient(public_uuid)
            if patient.graph_synced_revision >= patient.graph_revision:
                return public_uuid
            snapshot = self.registry.read_projection(public_uuid)
            properties = {
                "public_uuid": str(snapshot.public_uuid), "full_name": snapshot.full_name,
                "date_of_birth": snapshot.date_of_birth, "gender": snapshot.gender, "phone": snapshot.phone,
                "created_by_tenant_id": snapshot.created_by_tenant_id,
                "created_by_user_id": snapshot.created_by_user_id,
                "created_at": snapshot.created_at, "projection_revision": snapshot.revision,
            }
            identifiers = [{"id_type": kind, "id_value": value} for kind, value in snapshot.identifiers]
            revision = self.patient_management.apply_projection(properties, identifiers)
            if revision < snapshot.revision:
                raise ServiceError("SERVICE_UNAVAILABLE", "Patient synchronization is unavailable.")
            # Confirm only the requested snapshot. Another worker can confirm a newer revision.
            with atomic_sql(self.using):
                before = self.registry.lock_patient(public_uuid)
                confirmed = self.registry.confirm_revision(public_uuid, snapshot.revision)
                if not confirmed and before.graph_synced_revision < snapshot.revision:
                    raise ServiceError("SERVICE_UNAVAILABLE", "Patient synchronization is unavailable.")
                if confirmed and before.graph_synced_revision == 0:
                    self.audit.record("PATIENT_CREATED", "Patient", public_uuid, ip, user=before.created_by_user)
        except (OperationalError, ValueError) as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Patient synchronization is unavailable.") from exc
        return public_uuid

    def bootstrap_system_admin(self, email, password):
        """Provision the first system administrator from the local management command."""
        email = _email(email)
        password_hash = _password_hash(password)
        try:
            with atomic_sql(self.using):
                self.roles.check_system_bootstrap()
                account = self.users.create_user(
                    tenant_id=None, email=email, password_hash=password_hash, status="Active",
                )
                self.roles.assign_system_bootstrap(account.pk)
                self.audit.record("USER_CREATED", "User", account.public_uuid, "")
        except IntegrityError as exc:
            raise ServiceError("ALREADY_EXISTS", "Account already exists.") from exc
        return account
