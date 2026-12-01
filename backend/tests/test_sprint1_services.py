"""Service contracts that run against disposable PostgreSQL and Neo4j."""

from datetime import date
from io import StringIO
from uuid import uuid4

import pyotp
import pytest
from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from neo4j.exceptions import ServiceUnavailable

from backend.access_control.models import Role
from backend.access_control.repositories import RoleRepository
from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.models import UserAccount
from backend.identity_tenant.services import AccountService, RequestLimits
from backend.patient_management.repositories import PatientGraphRepository
from backend.patient_management.services import PatientService


pytestmark = pytest.mark.live_databases


@pytest.fixture
def accounts(migrated_sql, settings):
    """Use explicit test-only policy values and provision the approved Doctor role."""
    settings.AURA_AUTH_POLICY = dict(
        session_timeout_min=30, max_failed_attempts=3, lockout_seconds=60,
    )
    settings.AURA_MFA_KEY = "42" * 32
    role = Role.objects.using(migrated_sql.alias).create(name="Doctor")
    return AccountService(using=migrated_sql.alias), role


def test_mfa_enrollment_and_token_rotation(accounts, registry_patient_factory, monkeypatch):
    """A password token stays limited and a used TOTP cannot activate another session."""
    service, role = accounts
    patient = registry_patient_factory()
    user = UserAccount.objects.using(service.using).get(pk=patient.created_by_user_id)
    user.password_hash = make_password("fake-unit-password")
    user.save(update_fields=["password_hash"])
    RoleRepository(using=service.using).assign_roles(user.pk, [role.pk])
    pending = service.login(user.email, "fake-unit-password", "")
    assert pending["mfa_required"]
    actor = service.authenticate(pending["token"], allow_pending=True)
    enrollment = service.enroll_mfa(actor, "")
    credential, = service.credentials.list_credentials(user.pk, status="Pending")
    assert enrollment["secret"] not in credential.secret_encrypted
    assert service.sessions.get_session(actor.token_hash).mfa_pending
    code = pyotp.TOTP(enrollment["secret"]).now()
    active = service.verify_mfa(actor, code, "")
    assert service.authenticate(active["token"]).user.pk == user.pk
    with pytest.raises(ServiceError, match="session"):
        service.authenticate(pending["token"])
    another = service.login(user.email, "fake-unit-password", "")
    with pytest.raises(ServiceError, match="code"):
        service.verify_mfa(service.authenticate(another["token"], allow_pending=True), code, "")

    from datetime import timedelta
    from django.utils import timezone

    monkeypatch.setattr(timezone, "now", lambda: active["expires_at"] + timedelta(minutes=1))
    with pytest.raises(ServiceError) as expired:
        service.authenticate(active["token"])
    assert expired.value.code == "SESSION_EXPIRED"


def test_registration_retries_same_uuid_after_graph_failure(accounts, graph_schema, registry_patient_factory, monkeypatch):
    """A graph outage leaves a durable registry reservation and an exact retry confirms it."""
    service, role = accounts
    fixture = registry_patient_factory()
    user = UserAccount.objects.using(service.using).select_related("tenant").get(pk=fixture.created_by_user_id)
    service.roles.repository.assign_roles(user.pk, [role.pk])
    actor = service.roles.principal(user, mfa_pending=False)
    request = dict(full_name="Retry Patient", date_of_birth=date(1997, 3, 4), gender="test", phone="555-0191")
    retry_key = uuid4()
    apply = PatientGraphRepository.apply_projection

    def unavailable(*args):
        """Simulate a driver failure before graph commit."""
        raise ServiceUnavailable("test outage")

    monkeypatch.setattr(PatientGraphRepository, "apply_projection", unavailable)
    with pytest.raises(ServiceError, match="unavailable"):
        service.register_patient(actor, retry_key, request, (), "")
    pending = service.registry.find_registration(user.tenant_id, user.pk, retry_key)
    assert pending.graph_synced_revision == 0
    monkeypatch.setattr(PatientGraphRepository, "apply_projection", apply)
    confirmed = service.register_patient(actor, retry_key, request, (), "")
    assert confirmed == pending.public_uuid
    assert service.registry.get_patient(confirmed).graph_synced_revision == 1
    assert PatientService().search(dict(public_uuid=confirmed))[0]["full_name"] == request["full_name"]

    # A later identifier can be reconciled without replay from the original client.
    monkeypatch.setattr(PatientGraphRepository, "apply_projection", unavailable)
    with pytest.raises(ServiceError, match="unavailable"):
        service.add_identifier(actor, confirmed, "passport", str(retry_key), "")
    assert service.registry.get_patient(confirmed).graph_synced_revision == 1
    monkeypatch.setattr(PatientGraphRepository, "apply_projection", apply)
    assert set(service.registry.pending_patient_uuids()) == {fixture.public_uuid, confirmed}
    output = StringIO()
    call_command("reconcile_patient_graph", database=service.using, stdout=output)
    assert "Confirmed 2" in output.getvalue()
    assert not service.registry.pending_patient_uuids()
    assert service.registry.get_patient(confirmed).graph_synced_revision == 2


def test_rate_limit_is_shared_between_service_instances(accounts, settings):
    """A configured rate cap is enforced across workers through PostgreSQL."""
    service, _ = accounts
    settings.AURA_RATE_LIMITS = {"login": (2, 60)}
    RequestLimits(using=service.using).consume("login", "203.0.113.5")
    RequestLimits(using=service.using).consume("login", "203.0.113.5")
    with pytest.raises(ServiceError) as error:
        RequestLimits(using=service.using).consume("login", "203.0.113.5")
    assert error.value.code == "RATE_LIMITED"
    assert 1 <= error.value.retry_after <= 60
    RequestLimits(using=service.using).consume("login", "203.0.113.6")


def test_rate_limit_reports_stored_window_after_clock_adjustment(accounts, settings, monkeypatch):
    """Return the deadline of the stored quota window when an earlier timestamp arrives."""
    from datetime import UTC, datetime

    from django.utils import timezone


    service, _ = accounts
    settings.AURA_RATE_LIMITS = {"login": (1, 60)}
    limits = RequestLimits(using=service.using)
    timestamps = iter([datetime.fromtimestamp(second, UTC) for second in (121, 119)])
    monkeypatch.setattr(timezone, "now", lambda: next(timestamps))
    limits.consume("login", "203.0.113.5")
    with pytest.raises(ServiceError) as denial:
        limits.consume("login", "203.0.113.5")
    assert denial.value.retry_after == 61


def test_invalid_factors_lock_account_and_commit_audit(accounts, registry_patient_factory):
    """The threshold locks the user, records each failure, and prevents new sessions."""
    service, _ = accounts
    patient = registry_patient_factory()
    user = patient.created_by_user
    user.password_hash = make_password("temporary-password")
    user.save(update_fields=["password_hash"])
    for attempt in range(user.tenant.max_failed_attempts):
        with pytest.raises(ServiceError) as error:
            service.login(user.email, "wrong-password", "")
        expected = "ACCOUNT_LOCKED" if attempt == user.tenant.max_failed_attempts - 1 else "INVALID_CREDENTIALS"
        assert error.value.code == expected
    with pytest.raises(ServiceError) as error:
        service.login(user.email, "temporary-password", "")
    assert error.value.code == "ACCOUNT_LOCKED"
    events = service.audit.repository.list_events(tenant_id=user.tenant_id, action="LOGIN_FAILED")
    assert len(events) == user.tenant.max_failed_attempts + 1


def test_bootstrap_only_creates_first_system_admin(migrated_sql):
    """Seed the standard role catalog and allow a single initial system account."""
    call_command("bootstrap_sprint1", database=migrated_sql.alias, verbosity=0)
    service = AccountService(using=migrated_sql.alias)
    admin = service.bootstrap_system_admin("bootstrap@example.invalid", "initial-test-password")
    assert service.roles.principal(admin, mfa_pending=False).roles == {"System Administrator"}
    with pytest.raises(ServiceError) as error:
        service.bootstrap_system_admin("second@example.invalid", "initial-test-password")
    assert error.value.code == "ALREADY_EXISTS"

