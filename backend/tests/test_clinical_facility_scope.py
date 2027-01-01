"""DOC-05/06, FR-04/06/07 and NFR-06: verify sources, filters and tenant isolation."""

from datetime import date
from uuid import uuid4

import pytest

from backend.clinical_record.repositories import ClinicalEntryRepository
from backend.clinical_record.services import ClinicalEntryService
from backend.tests.clinical_requests import post
from backend.tests.test_clinical_attachments import PNG, _test_container, _upload, pytestmark
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_sprint1_api import _as_user, _facility_admin, _staff, _tenant, installation


# Register a second doctor and patient through the normal facility workflow.
@pytest.fixture
def facilities(lifecycle, neo4j_session):
    root, alpha, _, first = lifecycle
    tenant = _tenant(root, "Synthetic Beta")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    manager = _facility_admin(root, roles, tenant, "beta-manager@example.invalid")
    email = "beta-doctor@example.invalid"
    _staff(manager, roles["Doctor"], email)
    beta = _as_user(email)
    patient = post(beta, "/api/v1/patients/", {
        "full_name": "Synthetic Beta patient", "date_of_birth": "2000-01-02",
        "gender": "Female", "phone": "15550102", "identifiers": [],
    }, format="json")
    assert patient.status_code == 201, patient.data
    second = patient.data["public_uuid"]
    try:
        yield (alpha, first), (beta, second)
    finally:
        # Remove only the second patient's disposable graph fixtures.
        neo4j_session.run("""
            MATCH (p:Patient {public_uuid:$uuid})
            OPTIONAL MATCH (p)-->(e:ClinicalEntry)
            OPTIONAL MATCH (e)-[:HAS_VERSION|HAS_ATTACHMENT]->(child)
            DETACH DELETE child, e, p
        """, uuid=second).consume()


# Check the creator against the authenticated account and the stored properties.
def _check_source(doctor, patient, entry, graph):
    me = doctor.get("/api/v1/auth/me/").data
    stored = graph.run("""
        MATCH (:Patient {public_uuid:$patient})-->(e:ClinicalEntry {public_uuid:$entry})
        RETURN e.tenant_id AS tenant_id, e.clinician_id AS clinician_id,
               e.facility_name AS facility_name, e.clinician_name AS clinician_name
    """, patient=patient, entry=entry["public_uuid"]).single(strict=True).data()
    assert stored["facility_name"] == me["tenant_name"]
    assert stored["clinician_name"] == me["full_name"]
    assert stored["tenant_id"] and stored["clinician_id"]
    assert all(entry[key] == value for key, value in stored.items())
    return stored


# Check the actual summary and timeline independently for each doctor.
def test_tc10_local_provenance(facilities, neo4j_session):
    sources = []
    for doctor, patient in facilities:
        path = f"/api/v1/patients/{patient}/"
        payload = {"complaint": "Synthetic visit", "treatment_plan": "Review", "encounter_date": "2026-12-03"}
        result = post(doctor, path + "encounters/", payload, format="json")
        assert result.status_code == 201, result.data
        sources.append(_check_source(doctor, patient, result.data, neo4j_session))
        assert doctor.get(path + "summary/").data["care_plans"] == [result.data]
        assert doctor.get(path + "timeline/").data["entries"] == [result.data]
        for field in ("tenant_id", "clinician_id"):
            assert post(doctor, path + "encounters/", payload | {field: 1}, format="json").status_code == 422
    assert sources[0]["tenant_id"] != sources[1]["tenant_id"]
    assert sources[0]["clinician_id"] != sources[1]["clinician_id"]


# Seed one shared synthetic graph record without granting any new API access.
@pytest.fixture
def timeline_data(facilities, neo4j_session, monkeypatch):
    repo = ClinicalEntryRepository()
    doctor_a, shared = facilities[0]
    author = doctor_a.get("/api/v1/auth/me/").data["public_uuid"]
    sources = []
    entries = []
    for index, (doctor, patient) in enumerate(facilities):
        path = f"/api/v1/patients/{patient}/"
        visit = {
            "encounter_date": f"2026-12-0{4 - index}", "complaint": "Synthetic",
            "treatment_plan": "Review", "diagnoses": [{"description": "Test", "diagnosis_status": "active"}],
            "procedures": [{"procedure_name": "Test", "description": "Synthetic", "procedure_date": "2026-12-01"}],
        }
        result = post(doctor, path + "encounters/", visit, format="json")
        assert result.status_code == 201, result.data
        source = _check_source(doctor, patient, result.data, neo4j_session)
        sources.append(source)
        lab = {"exam_date": f"2026-12-0{2 + index}", "test_name": "Synthetic", "value": "3", "unit": "test"}
        assert post(doctor, path + "lab-results/", lab, format="json").status_code == 201
        local = doctor.get(path + "timeline/").data["entries"]
        assert {row["entry_type"] for row in local} == {
            "encounter", "diagnosis", "medical_procedure", "laboratory_result",
        }
        for row in local:
            assert all(row[field] == value for field, value in source.items())
            assert doctor.get(path + "timeline/", {"type": row["entry_type"]}).data["entries"] == [row]
        assert doctor.get(path + "timeline/", {"facility": source["tenant_id"]}).data["entries"] == local
        assert doctor.get(path + "timeline/", {"date_from": "2026-12-02"}).data["entries"] == [
            row for row in local if row["clinical_date"] >= date(2026, 12, 2)
        ]
        assert doctor.get(path + "timeline/", {
            "facility": source["tenant_id"], "type": "laboratory_result",
            "date_from": lab["exam_date"], "date_to": lab["exam_date"],
        }).data["entries"] == [row for row in local if row["entry_type"] == "laboratory_result"]
        assert doctor.get(path + "timeline/").data["entries"] == local
        for row in local:
            if index == 0:
                entries.append(row)
            else:
                content = row["content"]
                if row["entry_type"] == "encounter":
                    content = {"complaint": "Synthetic", "treatment_plan": "Review"}
                entries.append(repo.create(shared, source, row["entry_type"], row["clinical_date"], content))

    # Give only this doctor and patient a temporary grant during the test.
    def allowed(self, actor, patient_uuid, tenant_id):
        if str(actor.user.public_uuid) == author and str(patient_uuid) == shared:
            return tuple(item["tenant_id"] for item in sources)
        return (tenant_id,)

    path = f"/api/v1/patients/{shared}/"
    assert len(doctor_a.get(path + "timeline/").data["entries"]) == 4
    with monkeypatch.context() as patch:
        patch.setattr(ClinicalEntryService, "_read_facilities", allowed)
        yield doctor_a, path, sources, entries
    assert len(doctor_a.get(path + "timeline/").data["entries"]) == 4


# Check the actual Django response with a temporary two-facility grant.
def test_tc12_permitted_timeline_fixture(timeline_data):
    doctor, path, sources, entries = timeline_data
    response = doctor.get(path + "timeline/")
    assert response.status_code == 200
    rows = response.data["entries"]
    assert len(rows) == len(entries) == 8
    assert {row["public_uuid"] for row in rows} == {row["public_uuid"] for row in entries}
    assert [row["clinical_date"] for row in rows] == sorted(
        (row["clinical_date"] for row in entries), reverse=True,
    )
    for row in rows:
        source = next(item for item in sources if item["tenant_id"] == row["tenant_id"])
        assert all(row[field] == value for field, value in source.items())
    summary = doctor.get(path + "summary/")
    assert summary.status_code == 200
    for field in ("care_plans", "recent_diagnoses", "procedures"):
        assert {item["tenant_id"] for item in summary.data[field]} == {item["tenant_id"] for item in sources}
        for item in summary.data[field]:
            source = next(row for row in sources if row["tenant_id"] == item["tenant_id"])
            assert all(item[key] == value for key, value in source.items())


# Verify the API filters and clearing against the permitted timeline.
def test_tc13_permitted_filters_fixture(timeline_data):
    doctor, path, sources, entries = timeline_data
    tenants = [source["tenant_id"] for source in sources]
    url = path + "timeline/"
    initial = doctor.get(url).data["entries"]
    assert len(initial) == len(entries)
    day = "2026-12-03"
    for filters in (
        {"type": "laboratory_result"}, {"date_from": day}, {"date_to": day},
        {"facility": tenants[0]}, {"facility": tenants[1]},
        {"type": "laboratory_result", "date_from": day, "date_to": day, "facility": tenants[1]},
    ):
        expected = [row for row in initial if
                    row["entry_type"] == filters.get("type", row["entry_type"])
                    and row["tenant_id"] == filters.get("facility", row["tenant_id"])
                    and filters.get("date_from", "0001-01-01") <= row["clinical_date"].isoformat()
                    <= filters.get("date_to", "9999-12-31")]
        response = doctor.get(url, filters)
        assert response.status_code == 200 and expected and response.data["entries"] == expected
    assert doctor.get(url, {"facility": max(tenants) + 1}).data["entries"] == []
    assert doctor.get(url).data["entries"] == initial


# Check foreign reads, writes, filters and private files through Django.
def test_tc26_tenant_isolation(facilities, neo4j_session):
    _test_container()
    (alpha, first), (beta, second) = facilities
    path = f"/api/v1/patients/{second}/"
    body = {"exam_date": "2026-12-03", "test_name": "Private Beta result"}
    created = _upload(beta, path + "lab-results/", body, key=str(uuid4()))
    assert created.status_code == 201, created.data
    entry = created.data["public_uuid"]
    attachment = created.data["content"]["attachment_uuid"]
    detail = f"/api/v1/clinical-entries/{entry}/"
    download = f"/api/v1/attachments/{attachment}/"
    before = beta.get(path + "timeline/").data
    versions = beta.get(detail + "versions/").data
    for url in (path + "summary/", path + "timeline/", detail, detail + "versions/", download):
        denied = alpha.get(url)
        assert denied.status_code == 404
        assert "Private Beta result" not in str(denied.data)
    assert _upload(alpha, path + "lab-results/", body, key=str(uuid4())).status_code == 404
    assert post(alpha, detail + "sign/", {"version_number": 1}, format="json").status_code == 404
    assert post(alpha, detail + "corrections/", {
        "base_version_number": 1, "correction_reason": "Denied", "content": body,
    }, format="json").status_code == 404
    local = f"/api/v1/patients/{first}/timeline/"
    filtered = alpha.get(local, {"facility": created.data["tenant_id"]})
    assert filtered.status_code == 200 and filtered.data["entries"] == []
    assert beta.get(path + "timeline/").data == before
    assert beta.get(detail + "versions/").data == versions
    assert neo4j_session.run("""
        MATCH (:Patient {public_uuid:$patient})-->(e:ClinicalEntry)-[:HAS_ATTACHMENT]->(a)
        RETURN e.public_uuid AS entry, a.uuid AS attachment
    """, patient=second).single(strict=True).data() == {"entry": entry, "attachment": attachment}
    response = beta.get(download)
    assert response.status_code == 200 and b"".join(response.streaming_content) == PNG
    response.close()

