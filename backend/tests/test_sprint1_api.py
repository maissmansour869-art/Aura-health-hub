"""REST contract tests for auth, patient data, and tenant administration."""

from uuid import uuid4

import pyotp
import pytest
from django.db import connections
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from backend.identity_tenant.services import AccountService


@pytest.fixture
def installation(migrated_sql, graph_schema, settings):
    """Provision a test installation and a disposable System Administrator."""
    settings.AURA_SQL_ALIAS = migrated_sql.alias
    settings.AURA_AUTH_POLICY = dict(session_timeout_min=15, max_failed_attempts=3, lockout_seconds=60)
    settings.AURA_RATE_LIMITS = {scope: (80, 60) for scope in ("login", "mfa", "search")}
    settings.AURA_MFA_KEY = "37" * 32
    service = AccountService(using=migrated_sql.alias)
    service.bootstrap_system_admin("root@example.invalid", "test-initial-password")
    return service


def _as_user(email, *, mfa=True):
    """Open one client session and complete MFA when the role requires it."""
    client = APIClient()
    reply = client.post("/api/v1/auth/login/", {
        "email": email, "password": "test-initial-password",
    }, format="json")
    assert reply.status_code == 200, reply.data
    assert reply.data["mfa_required"] is mfa
    client.credentials(HTTP_AUTHORIZATION="Bearer " + reply.data["token"])
    if mfa:
        pending = client.get("/api/v1/auth/sessions/")
        assert pending.status_code == 403
        assert pending.data["error"]["code"] == "MFA_REQUIRED"
        enrolled = client.post("/api/v1/auth/mfa/enroll/", {}, format="json")
        assert enrolled.status_code == 201, enrolled.data
        code = pyotp.TOTP(enrolled.data["secret"]).now()
        reply = client.post("/api/v1/auth/mfa/verify/", {"code": code}, format="json")
        assert reply.status_code == 200, reply.data
        client.credentials(HTTP_AUTHORIZATION="Bearer " + reply.data["token"])
    return client


def _tenant(client, name):
    """Create a facility through the public tenant contract."""
    reply = client.post("/api/v1/tenants/", {
        "name": name, "tenant_type": "Clinic", "session_timeout_min": 30, "max_failed_attempts": 4,
    }, format="json")
    assert reply.status_code == 201, reply.data
    return reply.data["public_uuid"]


def _staff(client, role_id, email, tenant_uuid=None):
    """Create a staff account using only the API and supplied role identifier."""
    data = {"email": email, "password": "test-initial-password", "role_ids": [role_id]}
    if tenant_uuid:
        data["tenant_uuid"] = tenant_uuid
    reply = client.post("/api/v1/users/", data, format="json")
    assert reply.status_code == 201, reply.data
    assert "password" not in reply.data and "password_hash" not in reply.data
    return reply.data["public_uuid"]


def test_error_contract_and_routes_before_credentials():
    """Protected routes expose normalized token errors and the audit API is read-only."""
    client = APIClient()
    reply = client.get("/api/v1/tenants/")
    assert reply.status_code == 401
    assert reply.data["error"]["code"] == "TOKEN_INVALID"
    assert reply.data["error"]["request_id"] == reply["X-Request-ID"]
    assert reply["WWW-Authenticate"] == "Bearer"
    assert client.post("/api/v1/audit-logs/", {}, format="json").status_code == 405
    assert client.put("/api/v1/audit-logs/", {}, format="json").status_code == 405


@pytest.mark.live_databases
def test_administration_and_national_index_through_rest(installation, monkeypatch):
    """Exercise all documented endpoints and their most important cross-tenant gates."""
    root = _as_user("root@example.invalid")
    alpha = _tenant(root, "Alpha Clinic")
    beta = _tenant(root, "Beta Clinic")
    assert root.get("/api/v1/tenants/").status_code == 200
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    _staff(root, roles["Tenant Administrator"], "alpha-admin@example.invalid", alpha)
    _staff(root, roles["Tenant Administrator"], "beta-admin@example.invalid", beta)
    _staff(root, roles["Doctor"], "beta-doctor@example.invalid", beta)
    admin = _as_user("alpha-admin@example.invalid")
    outsider = _as_user("beta-admin@example.invalid")
    doctor_uuid = _staff(admin, roles["Doctor"], "doctor@example.invalid")
    assert client_codes(admin.get("/api/v1/users/"), doctor_uuid)
    assert not client_codes(outsider.get("/api/v1/users/"), doctor_uuid)
    assert outsider.patch(f"/api/v1/users/{doctor_uuid}/", {"status": "Inactive"}, format="json").status_code == 404
    wrong_scope = admin.post("/api/v1/users/", {
        "email": "wrong-scope@example.invalid", "password": "test-initial-password",
        "role_ids": [roles["Doctor"]], "tenant_uuid": beta,
    }, format="json")
    assert wrong_scope.status_code == 404
    denied = admin.post("/api/v1/users/", {
        "email": "escalation@example.invalid", "password": "test-initial-password",
        "role_ids": [roles["System Administrator"]],
    }, format="json")
    assert denied.status_code == 422

    doctor = _as_user("doctor@example.invalid")
    already_verified = doctor.post("/api/v1/auth/mfa/verify/", {"code": "000000"}, format="json")
    assert already_verified.status_code == 401 and already_verified.data["error"]["code"] == "TOKEN_INVALID"
    retry_key = str(uuid4())
    payload = {
        "full_name": "API Synthetic Patient", "date_of_birth": "1999-04-02", "gender": "test",
        "phone": "555-0131", "identifiers": [{"id_type": "passport", "id_value": retry_key}],
    }
    missing = doctor.post("/api/v1/patients/", payload, format="json")
    assert missing.status_code == 400 and missing.data["error"]["code"] == "INVALID_REQUEST"
    from neo4j.exceptions import ServiceUnavailable
    from backend.patient_management.repositories import PatientGraphRepository

    apply = PatientGraphRepository.apply_projection

    def lose_confirmation(repository, projection, identifiers):
        """Commit the graph and simulate losing the acknowledgement before SQL confirmation."""
        apply(repository, projection, identifiers)
        raise ServiceUnavailable("synthetic acknowledgement failure")

    with monkeypatch.context() as patch:
        patch.setattr(PatientGraphRepository, "apply_projection", lose_confirmation)
        failed = doctor.post("/api/v1/patients/", payload, format="json", HTTP_IDEMPOTENCY_KEY=retry_key)
    assert failed.status_code == 503 and failed.data["error"]["code"] == "SERVICE_UNAVAILABLE"
    creator = installation.users.find_by_email("doctor@example.invalid")
    reserved = installation.registry.find_registration(creator.tenant_id, creator.pk, retry_key)
    assert reserved.graph_synced_revision == 0
    created = doctor.post("/api/v1/patients/", payload, format="json", HTTP_IDEMPOTENCY_KEY=retry_key)
    assert created.status_code == 201, created.data
    public_uuid = created.data["public_uuid"]
    assert public_uuid == str(reserved.public_uuid)
    path = f"/api/v1/patients/{public_uuid}/"
    repeat = doctor.post("/api/v1/patients/", payload, format="json", HTTP_IDEMPOTENCY_KEY=retry_key)
    assert repeat.status_code == 201 and repeat.data["public_uuid"] == public_uuid
    mismatch = doctor.post(
        "/api/v1/patients/", payload | {"gender": "other"},
        format="json", HTTP_IDEMPOTENCY_KEY=retry_key,
    )
    assert mismatch.status_code == 409 and mismatch.data["error"]["code"] == "ALREADY_EXISTS"
    conflict = doctor.post("/api/v1/patients/", payload, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert conflict.status_code == 409 and conflict.data["error"]["code"] == "DUPLICATE_PATIENT"
    assert conflict.data["error"]["details"][0]["public_uuid"] == public_uuid
    assert "created_by_user_id" not in conflict.data["error"]["details"][0]
    candidate_access = installation.audit.repository.list_events(
        tenant_id=creator.tenant_id, user_id=creator.pk, action="VIEW_PATIENT", entity_id=public_uuid,
    )
    assert len(candidate_access) == 1
    invalid = doctor.post("/api/v1/patients/search/", {"id_type": "passport"}, format="json")
    assert invalid.status_code == 422 and invalid.data["error"]["details"]
    with CaptureQueriesContext(connections[installation.using]) as queries:
        search = doctor.post("/api/v1/patients/search/", {"full_name": payload["full_name"]}, format="json")
    assert search.status_code == 200 and search.data[0]["public_uuid"] == public_uuid
    assert all(
        '"patient"' not in query["sql"] and '"patient_identifier"' not in query["sql"]
        for query in queries.captured_queries
    )
    assert doctor.get(path).data["full_name"] == payload["full_name"]
    beta_doctor = _as_user("beta-doctor@example.invalid")
    national = beta_doctor.post("/api/v1/patients/search/", {"public_uuid": public_uuid}, format="json")
    assert national.status_code == 200 and national.data[0]["public_uuid"] == public_uuid
    assert beta_doctor.get(path).status_code == 200
    assert doctor.get("/api/v1/patients/invalid-uuid/").status_code == 400
    new_identifier = {"id_type": "national_id", "id_value": str(uuid4())}
    assert doctor.post(path + "identifiers/", new_identifier, format="json").status_code == 201
    assert doctor.post(path + "identifiers/", new_identifier, format="json").status_code == 201

    patient_credentials = {"email": "patient@example.invalid", "password": "test-initial-password"}
    assert outsider.post(path + "account/", patient_credentials, format="json").status_code == 404
    assert admin.post(path + "account/", patient_credentials, format="json").status_code == 201
    patient = _as_user("patient@example.invalid", mfa=False)
    assert patient.get(path).status_code == 200
    assert patient.get(f"/api/v1/patients/{uuid4()}/").status_code == 403
    assert patient.post("/api/v1/patients/search/", {"full_name": payload["full_name"]}, format="json").status_code == 403

    assert doctor.get("/api/v1/auth/sessions/").status_code == 200
    assert admin.patch(f"/api/v1/users/{doctor_uuid}/", {"status": "Inactive"}, format="json").status_code == 200
    assert doctor.get(path).status_code == 401
    global_events = root.get("/api/v1/audit-logs/").data
    tenant_events = admin.get("/api/v1/audit-logs/").data
    assert {"SEARCH_PATIENT", "VIEW_PATIENT", "USER_DEACTIVATED"} <= {row["action"] for row in tenant_events}
    assert len(global_events) > len(tenant_events)
    assert all(row["tenant_uuid"] == alpha for row in tenant_events)
    assert root.patch(f"/api/v1/tenants/{beta}/", {"status": "Suspended"}, format="json").status_code == 200
    assert outsider.get("/api/v1/users/").status_code == 401
    enrolled = patient.post("/api/v1/auth/mfa/enroll/", {}, format="json")
    assert enrolled.status_code == 201
    assert patient.get(path).data["error"]["code"] == "MFA_REQUIRED"
    verified = patient.post(
        "/api/v1/auth/mfa/verify/", {"code": pyotp.TOTP(enrolled.data["secret"]).now()}, format="json",
    )
    assert verified.status_code == 200
    patient.credentials(HTTP_AUTHORIZATION="Bearer " + verified.data["token"])
    assert patient.get(path).status_code == 200
    assert patient.post("/api/v1/auth/logout/", {}, format="json").status_code == 204
    assert patient.get(path).status_code == 401
    assert root.patch(f"/api/v1/tenants/{alpha}/", {"status": "Archived"}, format="json").status_code == 200
    assert admin.get("/api/v1/users/").status_code == 401
    assert installation.patient_management.get_patient(public_uuid)["public_uuid"] == public_uuid


def client_codes(reply, public_uuid):
    """Check membership without interpreting integer database identifiers."""
    assert reply.status_code == 200, reply.data
    return any(row["public_uuid"] == public_uuid for row in reply.data)

@pytest.mark.live_databases
def test_request_validation_quota_and_error_envelope(installation, settings, monkeypatch):
    """Return safe JSON for malformed requests, exhausted quota, and storage failures."""
    from django.db import OperationalError

    client = APIClient()
    settings.AURA_RATE_LIMITS = {"login": (1, 600), "mfa": (80, 60), "search": (80, 60)}
    invalid = client.generic("POST", "/api/v1/auth/login/", b"{", content_type="application/json")
    assert invalid.status_code == 400
    assert invalid.data["error"]["code"] == "INVALID_REQUEST"
    limited = client.post("/api/v1/auth/login/", {}, format="json")
    assert limited.status_code == 429 and limited.data["error"]["code"] == "RATE_LIMITED"
    assert 1 <= int(limited["Retry-After"]) <= 600

    def unavailable(*args):
        """Inject a SQL connection failure after request validation."""
        raise OperationalError("private database connection details")

    monkeypatch.setattr(AccountService, "login", unavailable)
    reply = client.post(
        "/api/v1/auth/login/", {"email": "root@example.invalid", "password": "synthetic"},
        format="json", REMOTE_ADDR="203.0.113.9",
    )
    assert reply.status_code == 503 and reply.data["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert "private database" not in reply.content.decode()
    assert reply["X-Request-ID"] == reply.data["error"]["request_id"]
    route = client.get("/api/v1/missing/")
    assert route.status_code == 404 and route.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.live_databases
@pytest.mark.parametrize("role", ("Pharmacist", "Insurance Reader"))
def test_restricted_staff_require_mfa_and_cannot_read_patient_index_or_audit(installation, role):
    """Verify MFA and the approved access restrictions for each restricted staff role."""
    root = _as_user("root@example.invalid")
    tenant = _tenant(root, "Restricted-role test facility")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    email = "restricted@example.invalid"
    _staff(root, roles[role], email, tenant)
    client = _as_user(email)
    for path in (f"/api/v1/patients/{uuid4()}/", "/api/v1/audit-logs/"):
        reply = client.get(path)
        assert reply.status_code == 403 and reply.data["error"]["code"] == "FORBIDDEN_ROLE"
    reply = client.post("/api/v1/patients/search/", {"public_uuid": str(uuid4())}, format="json")
    assert reply.status_code == 403 and reply.data["error"]["code"] == "FORBIDDEN_ROLE"


@pytest.mark.live_databases
def test_fifty_concurrent_national_index_searches(installation):
    """Measure the 3-second NFR-01 limit with 50 independently authenticated callers."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date, timedelta
    from hashlib import sha256
    from threading import Barrier
    from time import perf_counter

    from django.db import connections
    from django.utils import timezone

    service = installation
    clinics = tuple(
        service.tenants.create_tenant(
            name=f"Benchmark Clinic {index}", tenant_type="Clinic", status="Active",
            session_timeout_min=30, max_failed_attempts=5,
        )
        for index in (1, 2)
    )
    role = service.roles.repository.find_role("Doctor")
    users = []
    at = timezone.now()
    for index in range(50):
        user = service.users.create_user(
            tenant_id=clinics[index % len(clinics)].pk, email=f"benchmark-{index}@example.invalid",
            password_hash="unusable-fixture", status="Active",
        )
        service.roles.repository.assign_roles(user.pk, [role.pk])
        token = uuid4().hex
        service.sessions.create_session(
            user_id=user.pk, token_hash=sha256(token.encode()).hexdigest(), issued_at=at,
            last_activity_at=at, expires_at=at + timedelta(minutes=30),
        )
        users.append((user, token))
    doctor = service.roles.principal(users[0][0], mfa_pending=False)
    key = uuid4()
    phone = f"+1555{key.int % 10000000:07d}"
    patient_uuid = service.register_patient(doctor, key, {
        "full_name": str(key), "date_of_birth": date(1990, 7, 8), "gender": "test", "phone": phone,
    }, (("passport", str(key)),), "")
    criteria = (
        {"public_uuid": str(patient_uuid)},
        {"full_name": str(key), "date_of_birth": "1990-07-08"},
        {"phone": phone},
        {"id_type": "passport", "id_value": str(key)},
    )
    path = "/api/v1/patients/search/"
    gate = Barrier(50, timeout=15)

    def find(job):
        """Run one authenticated API search and close the worker's SQL connection."""
        token, filters = job
        client = APIClient()
        try:
            gate.wait()
            start = perf_counter()
            reply = client.post(path, filters, format="json", HTTP_AUTHORIZATION="Bearer " + token)
            elapsed = perf_counter() - start
            assert reply.status_code == 200, reply.data
            assert any(row["public_uuid"] == str(patient_uuid) for row in reply.data)
            return elapsed
        finally:
            connections[service.using].close()

    jobs = [(token, criteria[index % len(criteria)]) for index, (_, token) in enumerate(users)]
    with ThreadPoolExecutor(max_workers=50) as pool:
        slowest = max(pool.map(find, jobs))
    print(f"NFR-01 slowest of 50 concurrent API searches: {slowest:.3f}s")
    assert slowest <= 3, f"NFR-01 exceeded 3 seconds: {slowest:.3f}s"
