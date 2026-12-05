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


def _facility_admin(root, roles, tenant_uuid, email):
    """Provision a facility administrator before creating ordinary staff through the API."""
    _staff(root, roles["Tenant Administrator"], email, tenant_uuid)
    return _as_user(email)


def test_error_contract_and_routes_before_credentials():
    """Protected routes expose normalized token errors and the audit API is read-only."""
    client = APIClient()
    reply = client.get("/api/v1/tenants/")
    assert reply.status_code == 401
    assert reply.data["error"]["code"] == "TOKEN_INVALID"
    assert reply.data["error"]["request_id"] == reply["X-Request-ID"]
    assert reply["WWW-Authenticate"] == "Bearer"
    assert client.get("/api/v1/auth/me/").status_code == 401
    assert client.post("/api/v1/audit-logs/", {}, format="json").status_code == 405
    assert client.put("/api/v1/audit-logs/", {}, format="json").status_code == 405


# Verify that the current-user endpoint exposes assigned roles only after MFA.
@pytest.mark.live_databases
def test_current_user_identity_requires_active_session(installation):
    root = _as_user("root@example.invalid")
    root_identity = root.get("/api/v1/auth/me/")
    assert root_identity.status_code == 200 and root_identity.data["roles"] == ["System Administrator"]
    assert root_identity.data["tenant_uuid"] is None and root_identity.data["patient_uuid"] is None

    tenant = _tenant(root, "Role Clinic")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    email = "multi-role@example.invalid"
    account_id = _staff(root, roles["Tenant Administrator"], email, tenant)
    account = installation.users.find_by_email(email)
    # Represent a legacy assignment without permitting new privileged mixed-role requests.
    installation.roles.repository.assign_roles(account.pk, (roles["Doctor"],))
    reply = root.patch(f"/api/v1/users/{account_id}/", {"full_name": "Dual Role"}, format="json")
    assert reply.status_code == 200
    credentials = {"email": email, "password": "test-initial-password"}
    pending = APIClient()
    login = pending.post("/api/v1/auth/login/", credentials, format="json")
    assert set(login.data) == {"token", "mfa_required", "expires_at"}
    pending.credentials(HTTP_AUTHORIZATION="Bearer " + login.data["token"])
    denied = pending.get("/api/v1/auth/me/")
    assert denied.status_code == 403 and denied.data["error"]["code"] == "MFA_REQUIRED"
    assert "roles" not in denied.data

    active = _as_user(email)
    identity = active.get("/api/v1/auth/me/")
    assert identity.status_code == 200
    assert identity.data == {
        "public_uuid": account_id, "full_name": "Dual Role",
        "roles": ["Doctor", "Tenant Administrator"], "patient_uuid": None,
        "tenant_uuid": tenant, "tenant_name": "Role Clinic", "tenant_type": "Clinic",
    }
    assert identity["Cache-Control"] == "no-store"
    assert active.post("/api/v1/auth/logout/", {}, format="json").status_code == 204
    assert active.get("/api/v1/auth/me/").status_code == 401


# Verify that public audit filters intersect with existing facility authorization.
@pytest.mark.live_databases
def test_audit_public_uuid_filters_preserve_scope(installation):
    root = _as_user("root@example.invalid")
    alpha = _tenant(root, "Audit Alpha")
    beta = _tenant(root, "Audit Beta")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    alice = _staff(root, roles["Tenant Administrator"], "audit-alpha@example.invalid", alpha)
    bob = _staff(root, roles["Tenant Administrator"], "audit-beta@example.invalid", beta)
    manager = _as_user("audit-alpha@example.invalid")
    _as_user("audit-beta@example.invalid")
    base = "/api/v1/audit-logs/"
    for filters in ({"tenant_uuid": alpha}, {"user_uuid": alice}, {
        "tenant_uuid": alpha, "user_uuid": alice, "action": "LOGIN_SUCCESS",
    }):
        response = root.get(base, filters)
        assert response.status_code == 200 and response.data
        assert all(row["tenant_uuid"] == alpha and row["user_uuid"] == alice for row in response.data)
    outside = manager.get(base, {"tenant_uuid": beta, "user_uuid": bob})
    assert outside.status_code == 200 and outside.data == []
    assert manager.get(base, {"user_uuid": bob}).data == []
    assert root.get(base, {"tenant_uuid": beta, "user_uuid": alice}).data == []
    invalid = root.get(base, {"user_uuid": "invalid"})
    assert invalid.status_code == 422 and invalid.data["error"]["code"] == "VALIDATION_FAILED"


@pytest.mark.live_databases
def test_administration_and_national_index_through_rest(installation, monkeypatch):
    """Exercise all documented endpoints and their most important cross-tenant gates."""
    root = _as_user("root@example.invalid")
    alpha = _tenant(root, "Alpha Clinic")
    beta = _tenant(root, "Beta Clinic")
    assert root.get("/api/v1/tenants/").status_code == 200
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    admin = _facility_admin(root, roles, alpha, "alpha-admin@example.invalid")
    outsider = _facility_admin(root, roles, beta, "beta-admin@example.invalid")
    _staff(outsider, roles["Doctor"], "beta-doctor@example.invalid")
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
    linked = admin.post(path + "account/", patient_credentials, format="json")
    assert linked.status_code == 201
    patient_account_id = linked.data["public_uuid"]
    assert client_codes(admin.get("/api/v1/users/"), patient_account_id)
    assert client_codes(root.get("/api/v1/users/"), patient_account_id)
    assert root.patch(
        f"/api/v1/users/{patient_account_id}/", {"full_name": "Patient account"}, format="json",
    ).status_code == 200
    patient = _as_user("patient@example.invalid", mfa=False)
    own_identity = patient.get("/api/v1/auth/me/")
    assert own_identity.status_code == 200
    assert own_identity.data["patient_uuid"] == public_uuid and own_identity.data["roles"] == ["Patient"]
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
    admin = _facility_admin(root, roles, tenant, "restricted-admin@example.invalid")
    _staff(admin, roles[role], email)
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


@pytest.mark.live_databases
def test_duplicate_review_is_scoped_current_and_cannot_override_identifiers(installation, monkeypatch):
    """Require a current review by the submitting doctor for the unchanged registration."""
    import time
    from django.core import signing

    root = _as_user("root@example.invalid")
    alpha = _tenant(root, "Review Alpha")
    beta = _tenant(root, "Review Beta")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    alpha_admin = _facility_admin(root, roles, alpha, "review-alpha-admin@example.invalid")
    beta_admin = _facility_admin(root, roles, beta, "review-beta-admin@example.invalid")
    _staff(alpha_admin, roles["Doctor"], "review@example.invalid")
    _staff(alpha_admin, roles["Doctor"], "other-review@example.invalid")
    _staff(beta_admin, roles["Doctor"], "outside-review@example.invalid")
    doctor = _as_user("review@example.invalid")
    other_doctor = _as_user("other-review@example.invalid")
    outsider = _as_user("outside-review@example.invalid")
    endpoint = "/api/v1/patients/"
    identifier = {"id_type": "passport", "id_value": str(uuid4())}
    fields = {"full_name": "Shared Review Name", "date_of_birth": "1994-06-05",
              "gender": "female", "phone": "555-0151"}
    existing_body = fields | {"identifiers": [identifier]}
    created = doctor.post(endpoint, existing_body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert created.status_code == 201
    existing = created.data["public_uuid"]
    key = str(uuid4())

    duplicate = doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert duplicate.status_code == 409
    assert duplicate.data["error"]["details"][0]["public_uuid"] == existing
    assert duplicate["Cache-Control"] == "no-store"
    token = duplicate["Duplicate-Review-Token"]
    assert doctor.get(endpoint + existing + "/").status_code == 200
    assert doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code == 409

    exact = doctor.post(endpoint, existing_body, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert exact.status_code == 409 and exact.data["error"]["code"] == "DUPLICATE_PATIENT"
    assert "Duplicate-Review-Token" not in exact
    for client, body, retry_key, proof in (
        (doctor, fields, key, token + "tampered"),
        (doctor, fields, str(uuid4()), token),
        (doctor, existing_body, key, token),
        (other_doctor, fields, key, token),
        (outsider, fields, key, token),
    ):
        reply = client.post(endpoint, body, format="json", HTTP_IDEMPOTENCY_KEY=retry_key,
                            HTTP_DUPLICATE_REVIEW_TOKEN=proof)
        assert reply.status_code == 400 and reply.data["error"]["code"] == "INVALID_DUPLICATE_REVIEW_TOKEN"

    with monkeypatch.context() as patch:
        patch.setattr(signing.TimestampSigner, "timestamp",
                      lambda self: signing.b62_encode(int(time.time()) - 601))
        expired = doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=key)["Duplicate-Review-Token"]
    reply = doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=key,
                        HTTP_DUPLICATE_REVIEW_TOKEN=expired)
    assert reply.status_code == 400 and reply.data["error"]["code"] == "EXPIRED_DUPLICATE_REVIEW_TOKEN"

    new_identifier = {"id_type": "national_id", "id_value": str(uuid4())}
    reviewed_body = fields | {"identifiers": [new_identifier]}
    reviewed_key = str(uuid4())
    reviewed = doctor.post(endpoint, reviewed_body, format="json", HTTP_IDEMPOTENCY_KEY=reviewed_key)
    assert doctor.post(endpoint + existing + "/identifiers/", new_identifier, format="json").status_code == 201
    became_exact = doctor.post(endpoint, reviewed_body, format="json", HTTP_IDEMPOTENCY_KEY=reviewed_key,
                               HTTP_DUPLICATE_REVIEW_TOKEN=reviewed["Duplicate-Review-Token"])
    assert became_exact.status_code == 409 and "Duplicate-Review-Token" not in became_exact
    changed = doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=key,
                          HTTP_DUPLICATE_REVIEW_TOKEN=token)
    assert changed.status_code == 409 and changed["Duplicate-Review-Token"] != token
    assert changed.data["error"]["details"][0]["public_uuid"] == existing
    owner = installation.users.find_by_email("review@example.invalid")
    assert installation.registry.find_registration(owner.tenant_id, owner.pk, key) is None
    assert installation.registry.find_registration(owner.tenant_id, owner.pk, reviewed_key) is None


@pytest.mark.live_databases
def test_confirmed_duplicate_review_retries_one_uuid_and_audits_once(installation, monkeypatch):
    """Resume a confirmed reservation after graph failure without consuming the review twice."""
    from neo4j.exceptions import ServiceUnavailable
    from backend.patient_management.repositories import PatientGraphRepository

    root = _as_user("root@example.invalid")
    tenant = _tenant(root, "Retry Review Clinic")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    admin = _facility_admin(root, roles, tenant, "review-retry-admin@example.invalid")
    _staff(admin, roles["Doctor"], "review-retry@example.invalid")
    doctor = _as_user("review-retry@example.invalid")
    endpoint = "/api/v1/patients/"
    fields = {"full_name": "Another Shared Name", "date_of_birth": "1994-06-05",
              "gender": "female", "phone": "555-0152"}
    first = doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert first.status_code == 201
    key = str(uuid4())
    warning = doctor.post(endpoint, fields, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert warning.status_code == 409
    headers = {"HTTP_IDEMPOTENCY_KEY": key, "HTTP_DUPLICATE_REVIEW_TOKEN": warning["Duplicate-Review-Token"]}

    def graph_unavailable(*args):
        """Fail the isolated graph write after the SQL reservation."""
        raise ServiceUnavailable("synthetic graph outage")

    with monkeypatch.context() as patch:
        patch.setattr(PatientGraphRepository, "apply_projection", graph_unavailable)
        failed = doctor.post(endpoint, fields, format="json", **headers)
    assert failed.status_code == 503
    owner = installation.users.find_by_email("review-retry@example.invalid")
    reserved = installation.registry.find_registration(owner.tenant_id, owner.pk, key)
    assert reserved.graph_synced_revision == 0
    completed = doctor.post(endpoint, fields, format="json", **headers)
    assert completed.status_code == 201
    public_uuid = completed.data["public_uuid"]
    assert public_uuid == str(reserved.public_uuid) and public_uuid != first.data["public_uuid"]
    assert installation.patient_management.get_patient(public_uuid)["public_uuid"] == public_uuid
    replay = doctor.post(endpoint, fields, format="json", **headers)
    assert replay.status_code == 201 and replay.data["public_uuid"] == public_uuid
    attempted_reuse = doctor.post(endpoint, fields, format="json", **(headers | {"HTTP_IDEMPOTENCY_KEY": str(uuid4())}))
    assert attempted_reuse.status_code == 400
    for action in ("PATIENT_DUPLICATE_REVIEW_CONFIRMED", "PATIENT_CREATED"):
        assert len(installation.audit.repository.list_events(
            tenant_id=owner.tenant_id, user_id=owner.pk, action=action, entity_id=public_uuid,
        )) == 1


@pytest.mark.live_databases
def test_staff_administration_separates_system_and_facility_accounts(installation):
    """Enforce target role and tenant scope without side effects on denied writes."""
    root = _as_user("root@example.invalid")
    alpha = _tenant(root, "Staff Alpha")
    beta = _tenant(root, "Staff Beta")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    users = "/api/v1/users/"
    manager_id = _staff(root, roles["Tenant Administrator"], "staff-manager@example.invalid", alpha)
    other_manager_id = _staff(root, roles["Tenant Administrator"], "other-manager@example.invalid", beta)
    manager = _as_user("staff-manager@example.invalid")
    other_manager = _as_user("other-manager@example.invalid")
    ordinary = ("Doctor", "Pharmacist", "Insurance Reader")
    staff = {
        role: _staff(manager, roles[role], f"staff-{index}@example.invalid")
        for index, role in enumerate(ordinary)
    }
    doctor_id = staff["Doctor"]
    doctor = _as_user("staff-0@example.invalid")
    foreign_id = _staff(other_manager, roles["Doctor"], "foreign-staff@example.invalid")
    other_admin = installation.users.find_by_email("other-manager@example.invalid")
    installation.roles.repository.assign_roles(other_admin.pk, (roles["Doctor"],))

    def listed(client):
        reply = client.get(users)
        assert reply.status_code == 200
        return {str(row["public_uuid"]) for row in reply.data}

    assert {manager_id, other_manager_id} <= listed(root)
    assert listed(root).isdisjoint([*staff.values(), foreign_id])
    assert listed(manager) == set(staff.values())
    assert foreign_id in listed(other_manager)
    assert other_manager_id not in listed(other_manager)

    before = root.get("/api/v1/audit-logs/").data
    for client, target in ((root, doctor_id), (manager, foreign_id), (manager, manager_id)):
        for change in ({"full_name": "Denied"}, {"status": "Inactive"}):
            reply = client.patch(f"{users}{target}/", change, format="json")
            assert reply.status_code == 404 and reply.data["error"]["code"] == "NOT_FOUND"
    for index, (client, names, tenant_uuid, code) in enumerate((
        *((root, [role], alpha, 422) for role in ordinary),
        (root, ["Tenant Administrator", "Doctor"], alpha, 422),
        (manager, ["Doctor", "System Administrator"], alpha, 422),
        (manager, ["Tenant Administrator"], alpha, 422),
        (manager, ["Doctor", "Tenant Administrator"], alpha, 422),
        (manager, ["Doctor"], beta, 404),
    )):
        email = f"denied-staff-{index}@example.invalid"
        reply = client.post(users, {
            "email": email, "password": "test-initial-password", "tenant_uuid": tenant_uuid,
            "role_ids": [roles[name] for name in names],
        }, format="json")
        assert reply.status_code == code, reply.data
        assert installation.users.find_by_email(email) is None

    reply = root.post(users, {
        "email": "staff-0@example.invalid", "password": "test-initial-password", "tenant_uuid": alpha,
        "role_ids": [roles["Doctor"]],
    }, format="json")
    assert reply.status_code == 422 and reply.data["error"]["code"] == "VALIDATION_FAILED"

    assert root.get("/api/v1/audit-logs/").data == before
    for email in ("staff-0@example.invalid", "foreign-staff@example.invalid", "staff-manager@example.invalid"):
        account = installation.users.find_by_email(email)
        assert account.status == "Active" and account.full_name is None
    assert doctor.get("/api/v1/auth/me/").status_code == 200

    assert manager.patch(f"{users}{doctor_id}/", {"full_name": "Updated"}, format="json").data["full_name"] == "Updated"
    reply = root.patch(f"{users}{other_manager_id}/", {"full_name": "Updated admin"}, format="json")
    assert reply.status_code == 200 and reply.data["full_name"] == "Updated admin"
    for client, target, target_client in ((manager, doctor_id, doctor), (root, other_manager_id, other_manager)):
        reply = client.patch(f"{users}{target}/", {"status": "Inactive"}, format="json")
        assert reply.status_code == 200 and reply.data["status"] == "Inactive"
        assert target_client.get("/api/v1/auth/me/").status_code == 401
    assert {role.name for role in installation.roles.repository.roles_for_user(other_admin.pk)} == {
        "Doctor", "Tenant Administrator",
    }
    events = root.get("/api/v1/audit-logs/", {"action": "USER_DEACTIVATED"}).data
    assert {str(event["entity_id"]) for event in events} >= {doctor_id, other_manager_id}
