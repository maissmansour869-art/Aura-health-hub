"""SYS-04 / FR-71: test catalog management and clinical code links."""

from uuid import uuid4

import pytest
from django.db import OperationalError

from backend.audit.repositories import AuditRepository
from backend.tests.clinical_requests import post, patch
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_sprint1_api import installation


BASE = "/api/v1/reference-code-sets/"


# Create test-only sets and remove their codes when the test ends.
@pytest.fixture
def catalog(lifecycle, neo4j_session):
    root, _, _, _ = lifecycle
    set_ids = []

    # Add one set and one code through the public catalog API.
    def make(name, token="SYN-001"):
        created = post(root, BASE, {"name": name, "version": "1"}, format="json")
        assert created.status_code == 201, created.data
        set_uuid = created.data["uuid"]
        set_ids.append(set_uuid)
        code = post(root, f"{BASE}{set_uuid}/codes/", {
            "code": token, "display_name": name.title(), "active": True,
        }, format="json")
        assert code.status_code == 201, code.data
        return set_uuid, code.data

    try:
        yield make
    finally:
        neo4j_session.run(
            """
            MATCH (catalog:ReferenceCodeSet) WHERE catalog.uuid IN $set_ids
            OPTIONAL MATCH (catalog)-[:CONTAINS]->(code:ReferenceCode)
            DETACH DELETE code, catalog
            """,
            set_ids=set_ids,
        ).consume()


# TC-23: manage all six categories and enforce catalog access and uniqueness.
@pytest.mark.live_databases
def test_tc23_manage_reference_code_sets(lifecycle, catalog):
    root, doctor, _, _ = lifecycle
    assert root.get(f"{BASE}{uuid4()}/codes/").status_code == 404
    assert post(doctor, BASE, {"name": "Denied", "version": "1"}, format="json").status_code == 403
    names = ("diagnoses", "drugs", "units", "lab tests", "immunizations", "procedures")
    items = {name: catalog(name) for name in names}
    sets = {item["uuid"]: item for item in doctor.get(BASE).data}
    for name, (set_uuid, code) in items.items():
        path = f"{BASE}{set_uuid}/codes/"
        assert sets[set_uuid]["name"] == name
        assert doctor.get(path).data == [code]
        assert post(root, path, {"code": code["code"], "display_name": "Duplicate", "active": True},
                         format="json").status_code == 409
        assert patch(doctor, f"/api/v1/reference-codes/{code['uuid']}/", {"active": False},
                            format="json").status_code == 403
        key = str(uuid4())
        changed = patch(root, f"{BASE}{set_uuid}/", {"version": "2"}, format="json", HTTP_IDEMPOTENCY_KEY=key)
        assert changed.status_code == 200 and changed.data["version"] == "2"
        replay = patch(root, f"{BASE}{set_uuid}/", {"version": "2"}, format="json", HTTP_IDEMPOTENCY_KEY=key)
        assert replay.status_code == 200 and replay.data == changed.data
        changed = patch(root, f"/api/v1/reference-codes/{code['uuid']}/", {"display_name": "Updated", "active": False},
                             format="json")
        assert changed.status_code == 200, changed.data
        assert root.get(path).data == [code | {"display_name": "Updated", "active": False}]
        assert doctor.get(path).data == []


# TC-24: link standardized codes, reopen entries, and preserve signed history.
@pytest.mark.live_databases
def test_tc24_bind_codes_to_clinical_entries(lifecycle, catalog, neo4j_session):
    root, doctor, _, patient_uuid = lifecycle
    codes = {name: catalog(name)[1] for name in ("diagnoses", "units", "lab tests", "procedures")}
    base = f"/api/v1/patients/{patient_uuid}/"
    encounter = {
        "complaint": "Synthetic", "treatment_plan": "Follow up", "encounter_date": "2026-12-01",
        "diagnoses": [{"description": "Synthetic diagnosis", "diagnosis_status": "active",
                       "code_uuids": [codes["diagnoses"]["uuid"]]}],
        "vitals": [{"type": "temperature", "value": 37, "unit": "C", "code_uuids": [codes["units"]["uuid"]]}],
        "procedures": [{"procedure_name": "Synthetic procedure", "description": "Test", "procedure_date": "2026-12-01",
                        "code_uuids": [codes["procedures"]["uuid"]]}],
    }
    created = post(doctor, base + "encounters/", encounter, format="json")
    assert created.status_code == 201, created.data
    lab = {
        "exam_date": "2026-12-02", "test_name": "Synthetic lab", "value": "9", "unit": "mmol/L",
        "code_uuids": [codes["lab tests"]["uuid"]],
    }
    bad = post(doctor, base + "lab-results/", lab | {"code_uuids": [str(uuid4())]}, format="json")
    assert bad.status_code == 422
    assert doctor.get(base + "timeline/", {"type": "laboratory_result"}).data["entries"] == []
    result = post(doctor, base + "lab-results/", lab, format="json")
    assert result.status_code == 201, result.data
    lab_path = f"/api/v1/clinical-entries/{result.data['public_uuid']}/"
    assert post(doctor, lab_path + "sign/", {"version_number": 1}, format="json").status_code == 200

    # Check both the public content and the graph links after opening the record again.
    expected = {"diagnosis": "diagnoses", "vital_sign": "units", "medical_procedure": "procedures",
                "laboratory_result": "lab tests"}
    actual = {}
    entries = doctor.get(base + "timeline/").data["entries"]
    for entry in entries:
        name = expected.get(entry["entry_type"])
        if name:
            actual[entry["entry_type"]] = entry["content"]["code_references"][0]["uuid"]
            assert entry["content"]["code_references"][0]["uuid"] == codes[name]["uuid"]
    rows = neo4j_session.run(
        """
        MATCH (:Patient {public_uuid: $uuid})-->(entry:ClinicalEntry)-[:CODED_AS]->(code:ReferenceCode)
        RETURN entry.entry_type AS type, code.uuid AS uuid
        """,
        uuid=patient_uuid,
    )
    assert {row["type"]: row["uuid"] for row in rows} == actual
    assert len(actual) == len(expected)

    # A catalog update cannot rewrite the code label frozen in a signed version.
    old = doctor.get(lab_path + "versions/").data[0]
    code_uuid = codes["lab tests"]["uuid"]
    changed = patch(root, f"/api/v1/reference-codes/{code_uuid}/",
                         {"code": "RENAMED", "display_name": "New label", "active": False}, format="json")
    assert changed.status_code == 200
    assert doctor.get(lab_path + "versions/").data[0] == old
    assert post(doctor, base + "lab-results/", lab, format="json").status_code == 422

    # Change the current code only when the new version is signed.
    _, replacement = catalog("Other lab codes", token="OTHER")
    correction = post(doctor, lab_path + "corrections/", {
        "base_version_number": 1, "correction_reason": "Correct code",
        "content": lab | {"code_uuids": [replacement["uuid"]]},
    }, format="json")
    assert correction.status_code == 201, correction.data
    assert doctor.get(lab_path).data["content"]["code_uuids"] == [code_uuid]
    assert post(doctor, lab_path + "sign/", {"version_number": 2}, format="json").status_code == 200
    assert doctor.get(lab_path).data["content"]["code_uuids"] == [replacement["uuid"]]
    assert doctor.get(lab_path + "versions/").data[0] == old


# Show the recovery gap when Neo4j commits and PostgreSQL audit fails.
@pytest.mark.live_databases
def test_clinical_audit_failure_after_commit(lifecycle, neo4j_session, monkeypatch):
    _, doctor, _, patient_uuid = lifecycle
    path = f"/api/v1/patients/{patient_uuid}/allergies/"
    payload = {
        "clinical_date": "2026-12-01", "substance": "Synthetic test", "reaction": "Test",
        "severity": "mild", "allergy_status": "active",
    }

    # Fail the audit write after the real graph write has committed.
    def fail_audit(self, *args, **kwargs):
        raise OperationalError("Synthetic audit store outage")

    with monkeypatch.context() as patch:
        patch.setattr(AuditRepository, "append_event", fail_audit)
        reply = post(doctor, path, payload, format="json")
    assert reply.status_code == 503 and reply.data["error"]["code"] == "AUDIT_PENDING"
    assert neo4j_session.run(
        "MATCH (:Patient {public_uuid: $uuid})-[:HAS_ALLERGY]->(entry:Allergy) RETURN count(entry) AS total",
        uuid=patient_uuid,
    ).single(strict=True)["total"] == 1
