"""Verify the Sprint 2 role restrictions in TC-25 (FR-60, FR-08, FR-09, FR-71, NFR-06)."""

from uuid import uuid4

import pytest

from backend.identity_tenant.models import PatientMergeOperation
from backend.tests.clinical_requests import patch, post
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_patient_merge import ALLERGY, BASE as MERGES, pair
from backend.tests.test_reference_code_sets import BASE as CATALOGS, catalog
from backend.tests.test_sprint1_api import _as_user, _staff, installation


# Create real sessions for the six single-role accounts.
def _role_clients(pair):
    root, manager, doctor, merge_request = pair
    role_ids = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    clients = {"System Administrator": root, "Tenant Administrator": manager, "Doctor": doctor}
    for role, slug in (("Pharmacist", "pharmacist"), ("Insurance Reader", "insurance")):
        email = f"tc25-{slug}@example.invalid"
        _staff(manager, role_ids[role], email)
        clients[role] = _as_user(email)
    patient_email = "tc25-patient@example.invalid"
    source = merge_request["source_public_uuid"]
    provisioned = manager.post(f"/api/v1/patients/{source}/account/", {
        "email": patient_email, "password": "test-initial-password",
    }, format="json")
    assert provisioned.status_code == 201, provisioned.data
    clients["Patient"] = _as_user(patient_email, mfa=False)
    for role, client in clients.items():
        identity = client.get("/api/v1/auth/me/")
        assert identity.status_code == 200 and identity.data["roles"] == [role]
    return clients


# Check the backend's role error rather than accepting any failed response.
def _assert_denied(reply, role, operation):
    assert reply.status_code == 403, (role, operation, reply.status_code, reply.data)
    assert reply.data["error"]["code"] == "FORBIDDEN_ROLE", (role, operation, reply.data)


# Check clinical reads, writes, signatures and corrections for every role.
def _check_clinical_roles(clients, source):
    doctor = clients["Doctor"]
    patient_path = f"/api/v1/patients/{source}/"
    encounter = {"complaint": "Synthetic", "treatment_plan": "Follow up", "encounter_date": "2026-12-01"}
    writes = (
        ("encounters/", encounter),
        ("allergies/", ALLERGY),
        ("chronic-conditions/", {
            "condition_name": "Synthetic condition", "condition_status": "active", "onset_date": "2026-12-01",
        }),
        ("lab-results/", {"exam_date": "2026-12-01", "test_name": "Synthetic lab", "value": "5", "unit": "mmol/L"}),
        ("imaging-results/", {"exam_date": "2026-12-01", "imaging_type": "X-ray", "findings": "Synthetic finding"}),
    )
    created = []
    for suffix, payload in writes:
        reply = post(doctor, patient_path + suffix, payload, format="json")
        assert reply.status_code == 201, (suffix, reply.data)
        created.append(reply.data["public_uuid"])
    entry_path = f"/api/v1/clinical-entries/{created[0]}/"
    reads = (patient_path + "summary/", patient_path + "timeline/", entry_path, entry_path + "versions/")
    baseline = doctor.get(patient_path + "timeline/").data
    assert {entry["public_uuid"] for entry in baseline["entries"]} == set(created)
    sign = {"version_number": 1}
    missing_attachment = f"/api/v1/attachments/{uuid4()}/"
    assert doctor.get(missing_attachment).status_code == 404

    for role, client in clients.items():
        for path in reads:
            reply = client.get(path)
            if role == "Doctor":
                assert reply.status_code == 200, (path, reply.data)
            else:
                _assert_denied(reply, role, path)
        if role != "Doctor":
            _assert_denied(client.get(missing_attachment), role, "download attachment")
            for suffix, payload in writes:
                _assert_denied(post(client, patient_path + suffix, payload, format="json"), role, suffix)
            _assert_denied(post(client, entry_path + "sign/", sign, format="json"), role, "sign")
    assert doctor.get(patient_path + "timeline/").data == baseline
    assert doctor.get(entry_path).data["status"] == "unsigned"
    signed = post(doctor, entry_path + "sign/", sign, format="json")
    assert signed.status_code == 200 and signed.data["status"] == "signed"

    correction = {
        "base_version_number": 1, "correction_reason": "Synthetic correction",
        "content": encounter | {"treatment_plan": "Revised plan"},
    }
    for role, client in clients.items():
        if role != "Doctor":
            denied = post(client, entry_path + "corrections/", correction, format="json")
            _assert_denied(denied, role, "correct")
    assert len(doctor.get(entry_path + "versions/").data) == 1
    corrected = post(doctor, entry_path + "corrections/", correction, format="json")
    assert corrected.status_code == 201 and corrected.data["version_number"] == 2


# Check both catalog reads and all administrator-only mutations.
def _check_catalog_roles(clients, catalog):
    root = clients["System Administrator"]
    set_uuid, code = catalog("TC-25 synthetic set")
    set_path = f"{CATALOGS}{set_uuid}/"
    codes_path = set_path + "codes/"
    code_path = f"/api/v1/reference-codes/{code['uuid']}/"
    sets_before = root.get(CATALOGS).data
    codes_before = root.get(codes_path).data
    create_set = {"name": "TC-25 unauthorized set", "version": "1"}
    create_code = {"code": "TC25-NEW", "display_name": "Synthetic code", "active": True}
    for role, client in clients.items():
        for path in (CATALOGS, codes_path):
            response = client.get(path)
            if role in {"Doctor", "System Administrator"}:
                assert response.status_code == 200, (role, path, response.data)
            else:
                _assert_denied(response, role, path)
        if role != "System Administrator":
            _assert_denied(post(client, CATALOGS, create_set, format="json"), role, "create code set")
            _assert_denied(patch(client, set_path, {"version": "2"}, format="json"), role, "update code set")
            _assert_denied(post(client, codes_path, create_code, format="json"), role, "create code")
            _assert_denied(patch(client, code_path, {"active": False}, format="json"), role, "update code")
    assert root.get(CATALOGS).data == sets_before
    assert root.get(codes_path).data == codes_before
    assert patch(root, set_path, {"version": "2"}, format="json").status_code == 200
    assert post(root, codes_path, create_code, format="json").status_code == 201
    assert patch(root, code_path, {"active": False}, format="json").status_code == 200


# Check the two management roles and ensure denied calls reserve no operation.
def _check_merge_roles(clients, merge_request, sql_alias):
    operations = PatientMergeOperation.objects.using(sql_alias)
    before = operations.count()
    for role, client in clients.items():
        if role != "Tenant Administrator":
            _assert_denied(post(client, MERGES, merge_request, format="json"), role, "merge")
    assert operations.count() == before
    merged = post(clients["Tenant Administrator"], MERGES, merge_request, format="json")
    assert merged.status_code == 201 and merged.data["status"] == "merged", merged.data
    reverse_path = f"{MERGES}{merged.data['uuid']}/reverse/"
    reason = {"reason": "Synthetic reversal"}
    for role, client in clients.items():
        if role != "System Administrator":
            _assert_denied(post(client, reverse_path, reason, format="json"), role, "reverse merge")
    assert operations.count() == before + 1
    reversed_merge = post(clients["System Administrator"], reverse_path, reason, format="json")
    assert reversed_merge.status_code == 200 and reversed_merge.data["status"] == "reversed", reversed_merge.data
    assert operations.count() == before + 2


# Execute TC-25 against the real API and both temporary databases.
@pytest.mark.live_databases
def test_tc25_sprint2_role_restrictions(pair, catalog, migrated_sql):
    clients = _role_clients(pair)
    merge_request = pair[3]
    _check_clinical_roles(clients, merge_request["source_public_uuid"])
    _check_catalog_roles(clients, catalog)
    _check_merge_roles(clients, merge_request, migrated_sql.alias)

