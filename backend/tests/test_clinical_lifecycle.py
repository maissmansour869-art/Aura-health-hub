"""DOC-10 / FR-13: verify signing and corrections against TC-15 to TC-17."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest

from backend.aura_health_hub.errors import ServiceError
from backend.clinical_record.repositories import ClinicalEntryRepository
from backend.clinical_record.states import signing_state_for
from backend.tests.clinical_requests import post, patch
from backend.tests.test_sprint1_api import _as_user, _facility_admin, _staff, _tenant, installation


# Create a patient and two doctors using the disposable API installation.
@pytest.fixture
def lifecycle(installation, neo4j_session):
    ClinicalEntryRepository().initialize_schema()
    root = _as_user("root@example.invalid")
    facility = _tenant(root, "Lifecycle clinic")
    roles = {item["name"]: item["role_id"] for item in root.get("/api/v1/roles/").data}
    admin = _facility_admin(root, roles, facility, "lifecycle-manager@example.invalid")
    _staff(admin, roles["Doctor"], "author@example.invalid")
    _staff(admin, roles["Doctor"], "colleague@example.invalid")
    author, colleague = (_as_user(email) for email in ("author@example.invalid", "colleague@example.invalid"))
    patient = post(author, "/api/v1/patients/", {
        "full_name": "Synthetic signing patient", "date_of_birth": "1997-04-03",
        "gender": "Female", "phone": "15550483", "identifiers": [],
    }, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert patient.status_code == 201, patient.data
    patient_uuid = str(patient.data["public_uuid"])
    try:
        yield root, author, colleague, patient_uuid
    finally:
        # Remove only this patient's test entries and versions.
        neo4j_session.run(
            "MATCH (:Patient {public_uuid: $uuid})-->(entry:ClinicalEntry) "
            "OPTIONAL MATCH (entry)-[:HAS_VERSION]->(version:ClinicalEntryVersion) DETACH DELETE version, entry",
            uuid=patient_uuid,
        ).consume()
        neo4j_session.run(
            "MATCH (patient:Patient {public_uuid: $uuid}) DETACH DELETE patient", uuid=patient_uuid,
        ).consume()


# Create a small clinical entry and return its endpoint and original content.
def _allergy(author, patient_uuid):
    payload = {
        "clinical_date": "2026-12-01", "substance": "Synthetic", "reaction": "Original reaction",
        "severity": "mild", "allergy_status": "active",
    }
    result = post(author, f"/api/v1/patients/{patient_uuid}/allergies/", payload, format="json")
    assert result.status_code == 201, result.data
    return f"/api/v1/clinical-entries/{result.data['public_uuid']}/", payload, result.data


# TC-15: only the author can sign the selected version, and a repeat is rejected.
@pytest.mark.live_databases
def test_tc15_sign_own_entry(lifecycle):
    root, author, colleague, patient_uuid = lifecycle
    path, payload, entry = _allergy(author, patient_uuid)
    assert post(root, path + "sign/", {"version_number": 1}, format="json").status_code == 403
    assert post(colleague, path + "sign/", {"version_number": 1}, format="json").status_code == 403
    assert author.get(path).data["status"] == "unsigned"

    sign_key = str(uuid4())
    signed = post(author, path + "sign/", {"version_number": 1}, format="json", HTTP_IDEMPOTENCY_KEY=sign_key)
    assert signed.status_code == 200, signed.data
    replay = post(author, path + "sign/", {"version_number": 1}, format="json", HTTP_IDEMPOTENCY_KEY=sign_key)
    assert replay.status_code == 200 and replay.data == signed.data
    assert signed.data["status"] == "signed" and signed.data["signed_at"]
    assert signed.data["content"] == payload and signed.data["clinician_id"] == entry["clinician_id"]
    assert author.get(path).data == signed.data
    duplicate = post(author, path + "sign/", {"version_number": 1}, format="json")
    assert duplicate.status_code == 409 and duplicate.data["error"]["code"] == "CLINICAL_STATE_CONFLICT"
    versions = author.get(path + "versions/").data
    assert [(item["version_number"], item["status"]) for item in versions] == [(1, "signed")]
    assert versions[0]["signed_by"] == entry["clinician_id"]
    assert len(root.get("/api/v1/audit-logs/", {"action": "SIGN_CLINICAL_ENTRY"}).data) == 1


# TC-16: keep older versions and show corrections only once signed.
@pytest.mark.live_databases
def test_tc16_versioned_encounter_correction(lifecycle):
    root, author, colleague, patient_uuid = lifecycle
    patient_path = f"/api/v1/patients/{patient_uuid}/"
    original = {
        "complaint": "Initial complaint", "treatment_plan": "Initial plan", "encounter_date": "2026-12-01",
        "vitals": [{"type": "temperature", "value": 37, "unit": "C"}],
        "procedures": [{"procedure_name": "Synthetic", "description": "Initial procedure", "procedure_date": "2026-12-01"}],
    }
    result = post(author, patient_path + "encounters/", original, format="json")
    assert result.status_code == 201, result.data
    path = f"/api/v1/clinical-entries/{result.data['public_uuid']}/"
    change = {"base_version_number": 1, "correction_reason": "Update measurement", "content": original}
    assert post(author, path + "corrections/", change, format="json").status_code == 409

    signed = post(author, path + "sign/", {"version_number": 1}, format="json")
    assert signed.status_code == 200, signed.data
    signed_v1 = author.get(path + "versions/").data[0]
    summary = author.get(patient_path + "summary/").data
    assert summary["vitals"][0]["status"] == "signed"
    section_url = f"/api/v1/clinical-entries/{summary['vitals'][0]['public_uuid']}/"
    assert post(author, section_url + "sign/", {"version_number": 1}, format="json").status_code == 409

    corrected = original | {
        "treatment_plan": "Revised plan", "vitals": [{"type": "temperature", "value": 37.5, "unit": "C"}],
    }
    change["content"] = corrected
    assert post(colleague, path + "corrections/", change, format="json").status_code == 403
    assert post(author, path + "corrections/", change | {"correction_reason": "  "}, format="json").status_code == 422
    correction_key = str(uuid4())
    draft = post(author, path + "corrections/", change, format="json", HTTP_IDEMPOTENCY_KEY=correction_key)
    assert draft.status_code == 201, draft.data
    assert draft.data["version_number"] == 2 and draft.data["status"] == "unsigned"
    assert author.get(path).data == signed.data
    assert author.get(patient_path + "summary/").data["vitals"][0]["content"]["value"] == 37
    assert len(author.get(path + "versions/").data) == 2
    assert len(colleague.get(path + "versions/").data) == 1
    assert post(author, path + "corrections/", change, format="json").status_code == 409
    assert post(author, path + "sign/", {"version_number": 1}, format="json").status_code == 409

    revised = post(author, path + "sign/", {"version_number": 2}, format="json")
    assert revised.status_code == 200, revised.data
    replay = post(author, path + "corrections/", change, format="json", HTTP_IDEMPOTENCY_KEY=correction_key)
    assert replay.status_code == 201 and replay.data == draft.data
    assert revised.data["content"] == corrected
    assert revised.data["clinician_id"] == signed.data["clinician_id"]
    assert revised.data["facility_name"] == signed.data["facility_name"]
    summary = author.get(patient_path + "summary/").data
    assert [item["content"]["value"] for item in summary["vitals"]] == [37.5]
    assert author.get(section_url).status_code == 404

    assert post(author, path + "corrections/", change, format="json").status_code == 409
    third = post(author, path + "corrections/", {
        "base_version_number": 2, "correction_reason": "Clarify treatment",
        "content": corrected | {"treatment_plan": "Final plan"},
    }, format="json")
    assert third.status_code == 201 and third.data["version_number"] == 3
    assert author.get(path).data["content"] == corrected
    assert post(author, path + "sign/", {"version_number": 3}, format="json").status_code == 200
    versions = author.get(path + "versions/").data
    assert versions[0] == signed_v1
    assert [item["version_number"] for item in versions] == [1, 2, 3]
    assert [item["status"] for item in versions] == ["signed", "signed", "signed"]
    assert len(root.get("/api/v1/audit-logs/", {"action": "CORRECT_CLINICAL_ENTRY"}).data) == 2
    assert len(root.get("/api/v1/audit-logs/", {"action": "SIGN_CLINICAL_ENTRY"}).data) == 3


# TC-17: direct edits and deletion are denied, and concurrent signing cannot rewrite a version.
@pytest.mark.live_databases
def test_tc17_protect_signed_history(lifecycle):
    _, author, _, patient_uuid = lifecycle
    path, _, entry = _allergy(author, patient_uuid)
    barrier = Barrier(2, timeout=10)
    repository = ClinicalEntryRepository()

    # Have each thread try the same signature using its own graph session.
    def sign_once(_):
        barrier.wait()
        try:
            repository.apply_transition(
                UUID(patient_uuid), UUID(entry["public_uuid"]), entry["tenant_id"], entry["clinician_id"],
                sign_first_version,
            )
            return "signed"
        except ServiceError as exc:
            return exc.code

    # Sign only version one under the graph write lock.
    def sign_first_version(current):
        return signing_state_for(current).sign(current, 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(sign_once, range(2)))
    assert sorted(results) == ["CLINICAL_STATE_CONFLICT", "signed"]

    saved = author.get(path + "versions/").data
    for target in (path, path + "versions/", path + "versions/1/"):
        assert patch(author, target, {"reaction": "Rejected"}, format="json").status_code in (404, 405)
        assert author.delete(target).status_code in (404, 405)
    assert author.get(path + "versions/").data == saved

# TC-05 and TC-06: linked structured results are saved and signed on their own.
@pytest.mark.live_databases
@pytest.mark.parametrize(("suffix", "entry_type", "label", "relationship", "content"), [
    ("lab-results", "laboratory_result", "LaboratoryResult", "HAS_LAB_RESULT", {
        "test_name": "Synthetic lab test", "value": "9.0", "unit": "mmol/L", "reference_range": "4â€“10",
    }),
    ("imaging-results", "imaging_result", "ImagingResult", "HAS_IMAGING_RESULT", {
        "imaging_type": "Synthetic imaging study", "findings": "Synthetic finding", "impression": "Original impression",
    }),
])
def test_structured_result_has_its_own_lifecycle(lifecycle, neo4j_session, suffix, entry_type, label, relationship, content):
    _, author, _, patient_uuid = lifecycle
    base = f"/api/v1/patients/{patient_uuid}/"
    encounter = post(author, base + "encounters/", {
        "complaint": "Original complaint", "treatment_plan": "Original plan", "encounter_date": "2026-12-01",
    }, format="json")
    assert encounter.status_code == 201, encounter.data
    encounter_uuid = encounter.data["public_uuid"]
    payload = {"exam_date": "2026-12-03", "encounter_uuid": encounter_uuid, **content}
    assert post(author, base + suffix + "/", payload | {"encounter_uuid": str(uuid4())}, format="json").status_code == 422
    reply = post(author, base + suffix + "/", payload, format="json")
    assert reply.status_code == 201, reply.data
    assert reply.data["entry_type"] == entry_type
    result_uuid = reply.data["public_uuid"]
    path = f"/api/v1/clinical-entries/{result_uuid}/"
    assert author.get(path).data["content"] == payload
    assert neo4j_session.run(
        f"MATCH (:Encounter {{public_uuid: $encounter}})-[:{relationship}]->(result:{label} {{public_uuid: $result}}) "
        "RETURN result.public_uuid AS uuid", encounter=encounter_uuid, result=result_uuid,
    ).single(strict=True)["uuid"] == result_uuid

    encounter_path = f"/api/v1/clinical-entries/{encounter_uuid}/"
    assert post(author, encounter_path + "sign/", {"version_number": 1}, format="json").status_code == 200
    assert author.get(path).data["status"] == "unsigned"
    assert post(author, path + "sign/", {"version_number": 1}, format="json").status_code == 200

    # Correct the encounter without changing the linked result or its signature.
    updated_encounter = encounter.data["content"] | {"treatment_plan": "Updated plan"}
    draft = post(author, encounter_path + "corrections/", {
        "base_version_number": 1, "content": updated_encounter, "correction_reason": "Clarify plan",
    }, format="json")
    assert draft.status_code == 201, draft.data
    assert post(author, encounter_path + "sign/", {"version_number": 2}, format="json").status_code == 200
    assert author.get(path).data["content"] == payload

    corrected = payload | {"exam_date": "2026-12-04"}
    corrected.pop("encounter_uuid")
    draft = post(author, path + "corrections/", {
        "base_version_number": 1, "content": corrected, "correction_reason": "Correct examination date",
    }, format="json")
    assert draft.status_code == 201, draft.data
    assert author.get(path).data["content"] == payload
    revised = post(author, path + "sign/", {"version_number": 2}, format="json")
    assert revised.status_code == 200, revised.data
    assert revised.data["content"] == corrected | {"encounter_uuid": encounter_uuid}
    entries = author.get(base + "timeline/", {"type": entry_type}).data["entries"]
    assert [item["public_uuid"] for item in entries] == [result_uuid]
