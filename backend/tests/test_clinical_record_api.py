"""Verify the first clinical slice over the actual API and disposable databases."""

from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from backend.clinical_record.repositories import ClinicalRecordRepository
from backend.tests.clinical_requests import post
from backend.tests.test_sprint1_api import _as_user, _facility_admin, _staff, _tenant, installation


# Check clinical access, saving, search filters, and audit events.
@pytest.mark.live_databases
def test_clinical_record_api(installation, neo4j_session, request):
    ClinicalRecordRepository().initialize_schema()
    ClinicalRecordRepository().initialize_schema()
    root = _as_user("root@example.invalid")
    alpha = _tenant(root, "Clinical Alpha")
    beta = _tenant(root, "Clinical Beta")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    alpha_admin = _facility_admin(root, roles, alpha, "clinical-alpha-admin@example.invalid")
    beta_admin = _facility_admin(root, roles, beta, "clinical-beta-admin@example.invalid")
    _staff(alpha_admin, roles["Doctor"], "clinical-alpha@example.invalid")
    _staff(beta_admin, roles["Doctor"], "clinical-beta@example.invalid")
    doctor = _as_user("clinical-alpha@example.invalid")
    outsider = _as_user("clinical-beta@example.invalid")

    pending = APIClient()
    login = post(pending, "/api/v1/auth/login/", {
        "email": "clinical-alpha@example.invalid", "password": "test-initial-password",
    }, format="json")
    assert login.status_code == 200
    pending.credentials(HTTP_AUTHORIZATION="Bearer " + login.data["token"])

    registered = post(doctor, "/api/v1/patients/", {
        "full_name": "Synthetic clinical patient",
        "date_of_birth": "2001-02-03",
        "gender": "Female",
        "phone": "15550100",
        "identifiers": [],
    }, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert registered.status_code == 201, registered.data
    patient_uuid = str(registered.data["public_uuid"])
    path = f"/api/v1/patients/{patient_uuid}/"

    # Remove only the graph records created by this test.
    def remove_test_graph():
        neo4j_session.run(
            "MATCH (:Patient {public_uuid: $uuid})-->(entry:ClinicalEntry) "
            "OPTIONAL MATCH (entry)-[:HAS_VERSION]->(version:ClinicalEntryVersion) "
            "DETACH DELETE version, entry",
            uuid=patient_uuid,
        ).consume()
        neo4j_session.run(
            "MATCH (patient:Patient {public_uuid: $uuid}) DETACH DELETE patient",
            uuid=patient_uuid,
        ).consume()

    request.addfinalizer(remove_test_graph)

    assert doctor.get(path + "timeline/").data["entries"] == []
    assert doctor.get(path + "summary/").data["allergies"] == []
    assert pending.get(path + "summary/").status_code == 403
    assert alpha_admin.get(path + "summary/").status_code == 403
    assert root.get(path + "summary/").status_code == 403
    assert outsider.get(path + "summary/").status_code == 404

    encounter = {
        "complaint": "Synthetic complaint", "treatment_plan": "Synthetic plan",
        "encounter_date": "2026-12-28",
        "vitals": [{"type": "temperature", "value": 37.1, "unit": "C"}],
        "diagnoses": [{"description": "Synthetic diagnosis", "diagnosis_status": "provisional"}],
        "history": [{"history_type": "family", "description": "Synthetic history"}],
        "procedures": [{
            "procedure_name": "Synthetic procedure", "description": "Test",
            "procedure_date": "2026-12-28",
        }],
    }
    assert post(outsider, path + "encounters/", encounter, format="json").status_code == 404
    forged = post(doctor, path + "encounters/", encounter | {"tenant_id": 99}, format="json")
    assert forged.status_code == 422
    invalid = post(doctor, path + "encounters/", encounter | {
        "vitals": [{"type": "temperature", "value": "nan", "unit": "C"}],
    }, format="json")
    assert invalid.status_code == 422
    created = post(doctor, path + "encounters/", encounter, format="json")
    assert created.status_code == 201, created.data
    assert created.data["facility_name"] == "Clinical Alpha"
    assert created.data["status"] == "unsigned"
    assert created.data["content"] == encounter

    # Read the same entry by UUID and reject callers outside its scope.
    detail_path = f"/api/v1/clinical-entries/{created.data['public_uuid']}/"
    details = doctor.get(detail_path)
    assert details.status_code == 200 and details.data == created.data
    assert outsider.get(detail_path).status_code == 404
    assert root.get(detail_path).status_code == 403
    assert pending.get(detail_path).status_code == 403
    assert doctor.get(f"/api/v1/clinical-entries/{uuid4()}/").status_code == 404
    assert doctor.get("/api/v1/clinical-entries/invalid/").status_code == 400
    assert len(root.get("/api/v1/audit-logs/", {"action": "VIEW_CLINICAL_ENTRY"}).data) == 1

    allergy = post(doctor, path + "allergies/", {
        "clinical_date": "2026-12-27", "substance": "Test allergen", "reaction": "Test reaction",
        "severity": "mild", "allergy_status": "active",
    }, format="json")
    assert allergy.status_code == 201, allergy.data
    condition = post(doctor, path + "chronic-conditions/", {
        "condition_name": "Synthetic condition", "condition_status": "active", "onset_date": "2025-01-01",
    }, format="json")
    assert condition.status_code == 201, condition.data
    summary = doctor.get(path + "summary/")
    assert summary.status_code == 200, summary.data
    assert all(len(summary.data[key]) == 1 for key in (
        "care_plans", "allergies", "chronic_conditions", "recent_diagnoses", "vitals", "procedures", "history",
    ))
    assert summary.data["vitals"][0]["encounter_uuid"] == created.data["public_uuid"]

    timeline = doctor.get(path + "timeline/")
    assert timeline.status_code == 200, timeline.data
    entries = timeline.data["entries"]
    assert len(entries) == 7
    assert all(entry["tenant_id"] == created.data["tenant_id"] for entry in entries)
    assert [entry["clinical_date"] for entry in entries] == sorted(
        (entry["clinical_date"] for entry in entries), reverse=True,
    )
    query = doctor.get(path + "timeline/", {"type": "allergy", "date_to": "2026-12-27"})
    assert [item["public_uuid"] for item in query.data["entries"]] == [allergy.data["public_uuid"]]
    assert doctor.get(path + "timeline/", {"facility": created.data["tenant_id"] + 1}).data["entries"] == []
    assert doctor.get(path + "timeline/", {
        "date_from": "2026-12-28", "date_to": "2026-12-27",
    }).status_code == 422
    assert neo4j_session.run(
        "MATCH (:Patient {public_uuid: $uuid})-->(:ClinicalEntry)-[:HAS_VERSION]->(version:ClinicalEntryVersion) "
        "WHERE version.version_number = 1 RETURN count(version) AS total", uuid=patient_uuid
    ).single()["total"] == 7
    assert len(root.get("/api/v1/audit-logs/", {"action": "CREATE_CLINICAL_ENTRY"}).data) == 3
