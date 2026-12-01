"""Exercise the Phase 5 ISQL operations against the migrated test database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import IntegrityError, connections, transaction
from django.utils import timezone

from backend.access_control import repositories as access
from backend.access_control.models import Role
from backend.audit import repositories as audit
from backend.audit.models import AuditLogEntry
from backend.identity_tenant import repositories as identity
from backend.identity_tenant.models import Patient, PatientIdentifier


pytestmark = pytest.mark.live_databases


@pytest.fixture
def facilities(migrated_sql):
    """Create two tenants for repository isolation checks."""
    tenants = identity.TenantRepository(using=migrated_sql.alias)
    return [tenants.create_tenant(
        name=name, tenant_type="Clinic", status="Active", session_timeout_min=30, max_failed_attempts=5,
    ) for name in ("Clinic A", "Clinic B")]


def test_tenant_and_account_storage_obeys_explicit_scope(migrated_sql, facilities):
    """Verify that tenant and account storage obeys explicit scope."""
    alias = migrated_sql.alias
    first, second = facilities
    tenants = identity.TenantRepository(using=alias)
    accounts = identity.UserAccountRepository(using=alias)

    assert [tenant.pk for tenant in tenants.list_tenants()] == [first.pk, second.pk]
    assert tenants.update_tenant(first.public_uuid, status="Suspended", session_timeout_min=40)
    assert tenants.get_tenant(first.public_uuid).status == "Suspended"
    assert tenants.get_tenant(first.public_uuid).session_timeout_min == 40
    assert tenants.get_tenant(second.public_uuid).status == "Active"
    assert not tenants.update_tenant(uuid4(), status="Archived")

    left = accounts.create_user(tenant_id=first.pk, email="one@example.invalid", password_hash="opaque-1", status="Active")
    right = accounts.create_user(tenant_id=second.pk, email="two@example.invalid", password_hash="opaque-2", status="Active")
    assert accounts.find_by_email(left.email).tenant.public_uuid == first.public_uuid
    assert accounts.find_by_email("missing@example.invalid") is None
    assert accounts.get_user(right.public_uuid, tenant_id=first.pk) is None
    assert not accounts.update_user(right.public_uuid, tenant_id=first.pk, status="Inactive")
    assert accounts.get_user(right.public_uuid, tenant_id=None).status == "Active"
    assert accounts.update_user(left.public_uuid, tenant_id=first.pk, full_name="Changed", status="Inactive")
    assert [user.pk for user in accounts.list_users(tenant_id=first.pk)] == [left.pk]
    assert [user.pk for user in accounts.list_users(tenant_id=None)] == [left.pk, right.pk]
    assert accounts.update_user(left.public_uuid, tenant_id=first.pk, full_name=None)
    assert accounts.get_user(left.public_uuid, tenant_id=first.pk).full_name is None


def test_authentication_and_mfa_persistence(migrated_sql, facilities):
    """Verify that authentication and MFA persistence."""
    alias = migrated_sql.alias
    accounts = identity.UserAccountRepository(using=alias)
    mfa = identity.MfaCredentialRepository(using=alias)
    user = accounts.create_user(tenant_id=facilities[0].pk, email="mfa@example.invalid", password_hash="opaque", status="Active")
    other = accounts.create_user(tenant_id=facilities[1].pk, email="other@example.invalid", password_hash="opaque", status="Active")
    lock_until = timezone.now() + timedelta(minutes=5)
    assert accounts.record_failed_attempt(user.pk) == 1
    assert accounts.record_failed_attempt(user.pk) == 2
    assert accounts.set_locked_until(user.pk, lock_until)
    assert accounts.find_by_email(user.email).locked_until == lock_until
    assert accounts.clear_failed_attempts(user.pk)
    refreshed = accounts.find_by_email(user.email)
    assert (refreshed.failed_attempts, refreshed.locked_until) == (0, None)

    credential = mfa.create_credential(user_id=user.pk, credential_type="TOTP", secret_encrypted="opaque", status="Pending")
    assert mfa.list_credentials(user.pk, status="Active") == []
    assert not mfa.update_status(other.pk, credential.pk, status="Active")
    assert mfa.update_status(user.pk, credential.pk, status="Active")
    assert [row.pk for row in mfa.list_credentials(user.pk, status="Active")] == [credential.pk]
    assert mfa.list_credentials(other.pk) == []


def test_session_timestamps_rotation_and_scoped_revocation(migrated_sql, facilities):
    """Verify that session timestamps rotation and scoped revocation."""
    alias = migrated_sql.alias
    accounts = identity.UserAccountRepository(using=alias)
    sessions = identity.SessionRepository(using=alias)
    first, second = facilities
    left = accounts.create_user(tenant_id=first.pk, email="left@example.invalid", password_hash="opaque", status="Active")
    right = accounts.create_user(tenant_id=second.pk, email="right@example.invalid", password_hash="opaque", status="Active")
    at = timezone.now()

    def create(owner, token, expires):
        """Create the local synthetic test record with supplied overrides."""
        return sessions.create_session(
            user_id=owner.pk, token_hash=token, issued_at=at - timedelta(hours=1),
            last_activity_at=at - timedelta(minutes=5), expires_at=expires,
        )

    current = create(left, "pending-hash", at + timedelta(minutes=5))
    expired = create(left, "expired-hash", at)
    remaining = create(left, "remaining-hash", at + timedelta(minutes=5))
    foreign = create(right, "foreign-hash", at + timedelta(minutes=5))
    assert {item.pk for item in sessions.list_active_sessions(left.pk, at=at)} == {current.pk, remaining.pk}
    assert not sessions.rotate_token(right.pk, "pending-hash", "wrong-hash", at=at)
    assert sessions.rotate_token(left.pk, "pending-hash", "active-hash", at=at)
    assert sessions.get_session("pending-hash") is None
    assert sessions.get_session("active-hash").pk == current.pk

    assert sessions.update_activity(left.pk, current.pk, at=at, expires_at=at + timedelta(minutes=15))
    assert not sessions.update_activity(left.pk, current.pk, at=at - timedelta(seconds=1), expires_at=at + timedelta(minutes=15))
    assert not sessions.update_activity(left.pk, expired.pk, at=at, expires_at=at + timedelta(minutes=15))
    assert not sessions.revoke_session(right.pk, current.pk, at=at, reason="logout")
    assert sessions.revoke_session(left.pk, current.pk, at=at, reason="logout")
    assert not sessions.revoke_session(left.pk, current.pk, at=at, reason="again")
    assert sessions.get_session("active-hash").revoke_reason == "logout"
    assert sessions.revoke_tenant_sessions(first.pk, at=at, reason="tenant suspension") == 1
    assert sessions.get_session("remaining-hash").revoked_at == at
    assert sessions.get_session("expired-hash").revoked_at is None
    assert [row.pk for row in sessions.list_active_sessions(right.pk, at=at)] == [foreign.pk]
    assert sessions.revoke_user_sessions(right.pk, at=at, reason="deactivation") == 1


def test_role_assignment_and_append_only_audit(migrated_sql, facilities):
    """Verify that role assignment and append only audit."""
    alias = migrated_sql.alias
    accounts = identity.UserAccountRepository(using=alias)
    roles = access.RoleRepository(using=alias)
    events = audit.AuditRepository(using=alias)
    first, second = facilities
    doctor = Role.objects.using(alias).create(name="Doctor")
    reader = Role.objects.using(alias).create(name="Insurance Reader")
    assert roles.get_role(doctor.pk).name == "Doctor"
    assert roles.find_role("Doctor").pk == doctor.pk
    assert [role.pk for role in roles.list_roles()] == [doctor.pk, reader.pk]
    with transaction.atomic(using=alias):
        user = accounts.create_user(tenant_id=first.pk, email="doctor@example.invalid", password_hash="opaque", status="Active")
        roles.assign_roles(user.pk, [doctor.pk, reader.pk, doctor.pk])
    roles.assign_roles(user.pk, [doctor.pk])
    assert [role.pk for role in roles.roles_for_user(user.pk)] == [doctor.pk, reader.pk]
    with pytest.raises(ValueError, match="At least one role"):
        roles.assign_roles(user.pk, [])
    with pytest.raises(IntegrityError), transaction.atomic(using=alias):
        invalid = accounts.create_user(
            tenant_id=first.pk, email="invalid-role@example.invalid", password_hash="opaque", status="Active",
        )
        roles.assign_roles(invalid.pk, [reader.pk + 1000])
    assert accounts.find_by_email("invalid-role@example.invalid") is None

    at = timezone.now()
    first_event = events.append_event(
        tenant_id=first.pk, user_id=user.pk, action="LOGIN_SUCCESS", entity="account",
        entity_id=str(user.public_uuid), outcome="ok", ip_address="127.0.0.1", created_at=at,
    )
    second_event = events.append_event(
        tenant_id=second.pk, user_id=None, action="LOGIN_FAILED", entity="account",
        entity_id="test", outcome="denied", ip_address="127.0.0.1", created_at=at,
    )
    assert [event.pk for event in events.list_events(tenant_id=None)] == [second_event.pk, first_event.pk]
    assert events.list_events(tenant_id=first.pk, action="LOGIN_FAILED") == []
    assert [event.pk for event in events.list_events(tenant_id=first.pk, user_id=user.pk, action="LOGIN_SUCCESS")] == [first_event.pk]
    assert events.list_events(tenant_id=None, created_from=at + timedelta(seconds=1)) == []
    assert AuditLogEntry.objects.using(alias).count() == 2


def test_registry_reservation_revision_and_confirmed_only_account_link(migrated_sql, facilities):
    """Verify that registry reservation revision and confirmed only account link."""
    alias = migrated_sql.alias
    accounts = identity.UserAccountRepository(using=alias)
    registry = identity.PatientRegistryRepository(using=alias)
    first, second = facilities
    creator = accounts.create_user(tenant_id=first.pk, email="creator@example.invalid", password_hash="opaque", status="Active")
    key = uuid4()
    values = dict(
        tenant_id=first.pk, user_id=creator.pk, registration_key=key, registration_request_hash="a" * 64,
        full_name="Registry patient", date_of_birth=date(2001, 2, 3), gender="test", phone="555-0100",
    )
    with pytest.raises(ValueError, match="creator"):
        registry.reserve_patient(**(values | {"tenant_id": second.pk}), identifiers=[])
    with pytest.raises(ValueError, match="digest"):
        registry.reserve_patient(**(values | {"registration_request_hash": "plaintext"}), identifiers=[])
    patient = registry.reserve_patient(**values, identifiers=[("NationalID", "fixture-id")])
    assert registry.find_registration(first.pk, creator.pk, key).public_uuid == patient.public_uuid
    assert registry.find_registration(second.pk, creator.pk, key) is None
    assert registry.get_patient(patient.public_uuid).pk == patient.pk
    assert registry.find_identifier("NationalID", "fixture-id").patient_id == patient.pk
    assert registry.pending_patient_uuids() == [patient.public_uuid]

    with pytest.raises(IntegrityError):
        registry.reserve_patient(**(values | {"registration_key": uuid4()}), identifiers=[("Passport", "rolled-back"), ("NationalID", "fixture-id")])
    assert registry.find_identifier("Passport", "rolled-back") is None
    assert Patient.objects.using(alias).count() == 1
    with pytest.raises(ValueError, match="confirmed"):
        accounts.create_patient_account(patient.public_uuid, tenant_id=first.pk, email="portal@example.invalid", password_hash="opaque", status="Active")

    assert registry.add_identifier(patient.public_uuid, "Passport", "new-passport")[1]
    assert not registry.add_identifier(patient.public_uuid, "Passport", "new-passport")[1]
    snapshot = registry.read_projection(patient.public_uuid)
    assert snapshot.public_uuid == patient.public_uuid and snapshot.revision == 2
    assert snapshot.created_by_user_id == creator.pk
    assert set(snapshot.identifiers) == {("NationalID", "fixture-id"), ("Passport", "new-passport")}
    assert not registry.confirm_revision(patient.public_uuid, 3)
    assert registry.confirm_revision(patient.public_uuid, 1)
    assert registry.pending_patient_uuids() == [patient.public_uuid]
    assert registry.confirm_revision(patient.public_uuid, 2)
    assert not registry.confirm_revision(patient.public_uuid, 1)
    assert registry.pending_patient_uuids() == []

    portal = accounts.create_patient_account(patient.public_uuid, tenant_id=first.pk, email="portal@example.invalid", password_hash="opaque", status="Active")
    assert portal.patient_id == patient.pk
    with pytest.raises(IntegrityError):
        accounts.create_patient_account(patient.public_uuid, tenant_id=first.pk, email="duplicate@example.invalid", password_hash="opaque", status="Active")
    assert PatientIdentifier.objects.using(alias).count() == 2


def test_concurrent_identifier_retries_preserve_revision_and_snapshot(migrated_sql, registry_patient_factory):
    """Verify that concurrent identifier retries preserve revision and snapshot."""
    alias = migrated_sql.alias
    patient = registry_patient_factory()
    gate = Barrier(3)

    def add(kind, value):
        """Add one identifier through a separate worker connection."""
        try:
            gate.wait(timeout=10)
            return identity.PatientRegistryRepository(using=alias).add_identifier(patient.public_uuid, kind, value)[1]
        finally:
            connections[alias].close()

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(add, kind, value) for kind, value in (
            ("Passport", "parallel-a"), ("Passport", "parallel-a"), ("NationalID", "parallel-b"),
        )]
        assert sorted(future.result(timeout=30) for future in futures) == [False, True, True]

    snapshot = identity.PatientRegistryRepository(using=alias).read_projection(patient.public_uuid)
    assert snapshot.revision == 3
    assert snapshot.identifiers == (("NationalID", "parallel-b"), ("Passport", "parallel-a"))
