"""Identity & Tenant Management persistence through the ISQL boundary."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from string import hexdigits
from typing import TypedDict, Unpack
from uuid import UUID

from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import Exists, F, OuterRef, Q, Prefetch, QuerySet, prefetch_related_objects

from backend.access_control.permissions import PATIENT, AccountRoleScope

from .models import (
    MfaCredential,
    Patient,
    PatientIdentifier,
    RequestQuota,
    Session,
    Tenant,
    UserAccount,
)


class AccountChanges(TypedDict, total=False):
    """List the fields that the account update repository accepts."""
    email: str
    full_name: str | None
    status: str


@dataclass(frozen=True)
class PatientRegistrySnapshot:
    """Carry a consistent, revisioned SQL snapshot to Patient Management."""
    public_uuid: UUID
    full_name: str
    date_of_birth: date
    gender: str
    phone: str
    created_by_tenant_id: int
    created_by_user_id: int
    created_at: datetime
    revision: int
    identifiers: tuple[tuple[str, str], ...]


def atomic_sql(using: str):
    """Provide one SQL transaction for a service operation spanning repositories."""
    return transaction.atomic(using=using)


class UserAccountRepository:
    """Persist account identity and authentication state."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._using = using
        self._accounts = UserAccount.objects.using(using)

    def find_by_email(self, email: str) -> UserAccount | None:
        """Look up the account and its tenant for authentication."""
        return self._accounts.select_related("tenant").filter(email=email).first()

    def lock_user(self, user_id: int) -> UserAccount | None:
        """Lock the account and load the tenant policy and patient identity for authorization."""
        patient_identity = Prefetch("patient", queryset=Patient.objects.using(self._using).only("public_uuid"))
        return (self._accounts.select_related("tenant").select_for_update(of=("self",))
                .prefetch_related(patient_identity).filter(pk=user_id).first())

    def record_failed_attempt(self, user_id: int) -> int | None:
        """Atomically increment and read the consecutive attempt counter."""
        with transaction.atomic(using=self._using):
            account = self._accounts.filter(pk=user_id)
            if not account.update(failed_attempts=F("failed_attempts") + 1):
                return None
            return account.values_list("failed_attempts", flat=True).get()

    def set_locked_until(self, user_id: int, locked_until: datetime | None) -> bool:
        """Set the account lock expiry timestamp."""
        return bool(self._accounts.filter(pk=user_id).update(locked_until=locked_until))

    def clear_failed_attempts(self, user_id: int) -> bool:
        """Clear the counter and lock after successful authentication or elapsed lockout."""
        return bool(self._accounts.filter(pk=user_id).update(failed_attempts=0, locked_until=None))

    def list_users(
        self, *, tenant_id: int | None, role_scope: tuple[AccountRoleScope, ...] | None = None,
    ) -> list[UserAccount]:
        """Return accounts inside the supplied administrative scope."""
        return list(self._scoped(tenant_id, role_scope).select_related("tenant", "patient").order_by("pk"))

    def create_user(
        self, *, tenant_id: int | None, email: str, password_hash: str, status: str,
        full_name: str | None = None,
    ) -> UserAccount:
        """Persist the account and load its tenant for the public account response."""
        with transaction.atomic(using=self._using):
            account = self._accounts.create(
                tenant_id=tenant_id, email=email, password_hash=password_hash, status=status, full_name=full_name,
            )
            prefetch_related_objects([account], "tenant")
        return account

    def get_user(
        self, public_uuid: UUID, *, tenant_id: int | None, role_scope: tuple[AccountRoleScope, ...] | None = None,
    ) -> UserAccount | None:
        """Resolve an account by UUID within the supplied scope."""
        accounts = self._scoped(tenant_id, role_scope).filter(public_uuid=public_uuid)
        return accounts.select_related("tenant", "patient").first()

    def update_user(
        self, public_uuid: UUID, *, tenant_id: int | None,
        role_scope: tuple[AccountRoleScope, ...] | None = None, **changes: Unpack[AccountChanges],
    ) -> bool:
        """Change only allowed fields on an account in scope."""
        if changes.keys() - AccountChanges.__annotations__.keys():
            raise TypeError("Account update accepts email, full_name, and status.")
        account = self._scoped(tenant_id, role_scope).filter(public_uuid=public_uuid)
        return bool(account.update(**changes)) if changes else account.exists()

    def create_patient_account(
        self, patient_uuid: UUID, *, tenant_id: int | None, email: str, password_hash: str,
        status: str, full_name: str | None = None,
    ) -> UserAccount:
        """Link an account only after the initial graph revision is confirmed."""
        with transaction.atomic(using=self._using):
            patient = Patient.objects.using(self._using).select_for_update().get(public_uuid=patient_uuid)
            if patient.graph_synced_revision < 1:
                raise ValueError("Patient's initial graph revision must be confirmed before linking an account.")
            account = self._accounts.create(
                patient=patient, tenant_id=tenant_id, email=email, password_hash=password_hash,
                status=status, full_name=full_name,
            )
            prefetch_related_objects([account], "tenant")
            return account

    def _scoped(
        self, tenant_id: int | None, role_scope: tuple[AccountRoleScope, ...] | None,
    ) -> QuerySet[UserAccount]:
        """Apply tenant and account-role restrictions to the same SQL query."""
        accounts = self._accounts if tenant_id is None else self._accounts.filter(tenant_id=tenant_id)
        if role_scope is None:
            return accounts

        assigned = self._accounts.filter(pk=OuterRef("pk"), userrole__isnull=False).alias(
            assigned_role=F("userrole__role__name"),
        )
        # Keep linked patient accounts in scope without letting a staff role bypass the staff policy.
        visible = Q(patient_id__isnull=False) & ~Q(Exists(assigned.exclude(assigned_role=PATIENT)))
        for rule in role_scope:
            required = {rule.required_role} if rule.required_role else rule.allowed_roles
            visible |= (
                Q(tenant_id__isnull=not rule.tenant_bound, patient_id__isnull=True)
                & Q(Exists(assigned.filter(assigned_role__in=required)))
                & ~Q(Exists(assigned.exclude(assigned_role__in=rule.allowed_roles)))
            )
        return accounts.filter(visible)


class SessionRepository:
    """Manage hashed bearer sessions and inactivity state in PostgreSQL."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._sessions = Session.objects.using(using)

    def create_session(
        self, *, user_id: int, token_hash: str, issued_at: datetime, last_activity_at: datetime,
        expires_at: datetime, mfa_pending: bool = False,
    ) -> Session:
        """Persist a token digest and its initial session state."""
        return self._sessions.create(
            user_id=user_id, token_hash=token_hash, issued_at=issued_at,
            last_activity_at=last_activity_at, expires_at=expires_at, mfa_pending=mfa_pending,
        )

    def get_session(self, token_hash: str) -> Session | None:
        """Resolve session state by a bearer-token digest."""
        return self._sessions.filter(token_hash=token_hash).first()

    def update_activity(self, user_id: int, session_id: int, *, at: datetime, expires_at: datetime) -> bool:
        """Advance activity and expiry without moving activity backward."""
        active = self._active_at(at).filter(user_id=user_id, pk=session_id, last_activity_at__lte=at)
        return bool(active.update(last_activity_at=at, expires_at=expires_at))

    def mark_mfa_pending(self, user_id, session_id):
        """Require a successful verification on the session used for enrollment."""
        return bool(self._sessions.filter(user_id=user_id, pk=session_id).update(mfa_pending=True))

    def activate(self, user_id, token_hash, replacement_hash, *, at, expires_at):
        """Complete MFA and replace the limited token in one conditional update."""
        return bool(self._active_at(at).filter(
            user_id=user_id, token_hash=token_hash, mfa_pending=True,
        ).update(token_hash=replacement_hash, mfa_pending=False, last_activity_at=at, expires_at=expires_at))

    def rotate_token(self, user_id: int, token_hash: str, replacement_hash: str, *, at: datetime) -> bool:
        """Replace the token digest only while the old session remains active."""
        active = self._active_at(at).filter(user_id=user_id, token_hash=token_hash)
        return bool(active.update(token_hash=replacement_hash))

    def revoke_session(self, user_id: int, session_id: int, *, at: datetime, reason: str) -> bool:
        """Revoke an active session owned by the specified account."""
        active = self._active_at(at).filter(user_id=user_id, pk=session_id)
        return bool(active.update(revoked_at=at, revoke_reason=reason))

    def list_active_sessions(self, user_id: int, *, at: datetime) -> list[Session]:
        """List the account's unrevoked, unexpired sessions."""
        return list(self._active_at(at).filter(user_id=user_id).order_by("-last_activity_at", "-pk"))

    def revoke_user_sessions(self, user_id: int, *, at: datetime, reason: str, keep_session_id=None) -> int:
        """Revoke all active sessions for the account, optionally preserving the current one."""
        active = self._active_at(at).filter(user_id=user_id)
        if keep_session_id is not None:
            active = active.exclude(pk=keep_session_id)
        return active.update(revoked_at=at, revoke_reason=reason)

    def revoke_tenant_sessions(self, tenant_id: int, *, at: datetime, reason: str) -> int:
        """Revoke all active sessions owned by accounts in a suspended tenant."""
        return self._active_at(at).filter(user__tenant_id=tenant_id).update(revoked_at=at, revoke_reason=reason)

    def _active_at(self, at: datetime) -> QuerySet[Session]:
        """Select sessions that are unrevoked and unexpired at the supplied time."""
        return self._sessions.filter(revoked_at__isnull=True, expires_at__gt=at)


class MfaCredentialRepository:
    """Store encrypted credentials and atomically claim TOTP steps."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._credentials = MfaCredential.objects.using(using)

    def list_credentials(self, user_id: int, *, status: str | None = None) -> list[MfaCredential]:
        """List an account's credentials, optionally in one lifecycle state."""
        credentials = self._credentials.filter(user_id=user_id)
        if status is not None:
            credentials = credentials.filter(status=status)
        return list(credentials.order_by("pk"))

    def update_status(self, user_id: int, credential_id: int, *, status: str) -> bool:
        """Change the status of a credential owned by the account."""
        return bool(self._credentials.filter(user_id=user_id, pk=credential_id).update(status=status))

    def create_credential(
        self, *, user_id: int, credential_type: str, secret_encrypted: str, status: str,
    ) -> MfaCredential:
        """Store a new encrypted enrollment under the owning account."""
        return self._credentials.create(
            user_id=user_id, type=credential_type, secret_encrypted=secret_encrypted, status=status,
        )

    def consume_step(self, credential: MfaCredential, step: int) -> bool:
        """Atomically activate a credential and prevent reuse of any older step."""
        return bool(self._credentials.filter(
            pk=credential.pk, user_id=credential.user_id, status=credential.status,
        ).filter(Q(last_used_step__isnull=True) | Q(last_used_step__lt=step)).update(
            last_used_step=step, status="Active",
        ))


class RateLimitRepository:
    """Persist rate-limit counters in Identity & Tenant's SQL store."""

    def __init__(self, *, using=DEFAULT_DB_ALIAS):
        """Bind quota reads and writes to the configured store."""
        self._using = using
        self._quotas = RequestQuota.objects.using(using)

    def increment(self, key: str, window_end: int, limit: int) -> int | None:
        """Consume quota under a row lock or return the deadline for a full window."""
        with transaction.atomic(using=self._using):
            quota, _ = self._quotas.select_for_update().get_or_create(
                key=key, defaults={"window_end": window_end, "count": 0},
            )
            if quota.window_end < window_end:
                quota.window_end = window_end
                quota.count = 0
            if quota.count >= limit:
                return quota.window_end
            quota.count += 1
            quota.save(update_fields=["window_end", "count"])
        return None


class TenantRepository:
    """Persist tenant lifecycle and authentication policy in PostgreSQL."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._tenants = Tenant.objects.using(using)

    def list_tenants(self) -> list[Tenant]:
        """Read all tenant rows after service authorization."""
        return list(self._tenants.order_by("pk"))

    def create_tenant(
        self, *, name: str, tenant_type: str, status: str, session_timeout_min: int,
        max_failed_attempts: int,
    ) -> Tenant:
        """Persist a tenant with explicit lifecycle and policy values."""
        return self._tenants.create(
            name=name, tenant_type=tenant_type, status=status, session_timeout_min=session_timeout_min,
            max_failed_attempts=max_failed_attempts,
        )

    def get_tenant(self, public_uuid: UUID) -> Tenant | None:
        """Resolve a tenant's external UUID."""
        return self._tenants.filter(public_uuid=public_uuid).first()

    def update_tenant(
        self, public_uuid: UUID, *, status: str | None = None, session_timeout_min: int | None = None,
        max_failed_attempts: int | None = None,
    ) -> bool:
        """Apply the supplied lifecycle and policy fields."""
        changes = {
            name: value for name, value in (
                ("status", status), ("session_timeout_min", session_timeout_min),
                ("max_failed_attempts", max_failed_attempts),
            ) if value is not None
        }
        tenant = self._tenants.filter(public_uuid=public_uuid)
        return bool(tenant.update(**changes)) if changes else tenant.exists()


class PatientRegistryRepository:
    """Manage durable patient reservations, identifiers, and projection confirmations."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._using = using
        self._patients = Patient.objects.using(using)
        self._identifiers = PatientIdentifier.objects.using(using)

    def find_registration(self, tenant_id: int, user_id: int, registration_key: UUID) -> Patient | None:
        """Look up a retry key inside the originating tenant and user scope."""
        return self._patients.filter(
            created_by_tenant_id=tenant_id, created_by_user_id=user_id, registration_key=registration_key,
        ).first()

    def reserve_patient(
        self, *, tenant_id: int, user_id: int, registration_key: UUID, registration_request_hash: str,
        full_name: str, date_of_birth: date, gender: str, phone: str,
        identifiers: Iterable[tuple[str, str]] = (),
    ) -> Patient:
        """Commit a patient UUID and its initial identifier pairs atomically."""
        if len(registration_request_hash) != 64 or any(c not in hexdigits for c in registration_request_hash):
            raise ValueError("Registration requires a hexadecimal SHA-256 digest.")
        with transaction.atomic(using=self._using):
            creator = UserAccount.objects.using(self._using).select_for_update().filter(
                pk=user_id, tenant_id=tenant_id,
            )
            if not creator.exists():
                raise ValueError("Patient registration requires a creator in the specified tenant.")
            patient = self._patients.create(
                created_by_tenant_id=tenant_id, created_by_user_id=user_id, registration_key=registration_key,
                registration_request_hash=registration_request_hash, full_name=full_name,
                date_of_birth=date_of_birth, gender=gender, phone=phone,
            )
            self._identifiers.bulk_create([
                PatientIdentifier(patient_id=patient.pk, id_type=kind, id_value=value) for kind, value in identifiers
            ])
            return patient

    def get_patient(self, public_uuid: UUID) -> Patient | None:
        """Resolve the patient record by its public UUID."""
        return self._patients.filter(public_uuid=public_uuid).first()

    def add_identifier(self, public_uuid: UUID, id_type: str, id_value: str) -> tuple[PatientIdentifier, bool]:
        """Reserve a pair and advance the revision once for a newly created identifier."""
        with transaction.atomic(using=self._using):
            patient = self._patients.select_for_update().get(public_uuid=public_uuid)
            identifier, created = self._identifiers.get_or_create(
                patient_id=patient.pk, id_type=id_type, id_value=id_value,
            )
            if created:
                patient.graph_revision += 1
                patient.save(using=self._using, update_fields=["graph_revision"])
            return identifier, created

    def read_projection(self, public_uuid: UUID) -> PatientRegistrySnapshot | None:
        """Read a consistent revision and identifier set while holding the patient row lock."""
        with transaction.atomic(using=self._using):
            patient = self._patients.select_for_update().filter(public_uuid=public_uuid).first()
            if patient is None:
                return None
            # Identifier writers take the same row lock before creating a pair and advancing the revision.
            identifiers = self._identifiers.filter(patient_id=patient.pk).order_by("id_type", "id_value")
            return PatientRegistrySnapshot(
                public_uuid=patient.public_uuid, full_name=patient.full_name, date_of_birth=patient.date_of_birth,
                gender=patient.gender, phone=patient.phone, created_by_tenant_id=patient.created_by_tenant_id,
                created_by_user_id=patient.created_by_user_id, created_at=patient.created_at,
                revision=patient.graph_revision, identifiers=tuple(identifiers.values_list("id_type", "id_value")),
            )

    def lock_patient(self, public_uuid: UUID) -> Patient:
        """Lock the reservation while confirming a revision and its audit event."""
        return self._patients.select_related("created_by_user").select_for_update(
            of=("self",),
        ).get(public_uuid=public_uuid)

    def confirm_revision(self, public_uuid: UUID, revision: int) -> bool:
        """Confirm the acknowledged graph revision without regressing stored state."""
        return bool(self._patients.filter(
            public_uuid=public_uuid, graph_synced_revision__lt=revision, graph_revision__gte=revision,
        ).update(graph_synced_revision=revision))

    def pending_patient_uuids(self) -> list[UUID]:
        """List registry UUIDs whose current revision needs graph confirmation."""
        pending = self._patients.filter(graph_synced_revision__lt=F("graph_revision")).order_by("pk")
        return list(pending.values_list("public_uuid", flat=True))

    def find_identifier(self, id_type: str, id_value: str) -> PatientIdentifier | None:
        """Look up the globally reserved identifier pair."""
        return self._identifiers.filter(id_type=id_type, id_value=id_value).first()
