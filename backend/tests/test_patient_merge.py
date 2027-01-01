"""Cover ADM-09 and SYS-06 while keeping both original patient records."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.db import OperationalError, connections
from neo4j.exceptions import ServiceUnavailable
from rest_framework.test import APIClient

from backend.audit.repositories import AuditRepository
from backend.identity_tenant.models import PatientMergeOperation
from backend.patient_management.merge_repositories import PatientMergeRepository
from backend.patient_management.merge_services import PatientMergeService
from backend.tests.clinical_requests import post
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_sprint1_api import _as_user, _facility_admin, _staff, _tenant, installation


BASE = "/api/v1/patient-merges/"
ALLERGY = {
    "clinical_date": "2026-12-01", "substance": "Synthetic", "reaction": "Test",
    "severity": "mild", "allergy_status": "active",
}


# Register a second identity using the existing duplicate review path.
@pytest.fixture
def pair(lifecycle, neo4j_session):
    root, doctor, _, source = lifecycle
    tenant = doctor.get("/api/v1/auth/me/").data["tenant_uuid"]
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    manager = _facility_admin(root, roles, tenant, "merge-manager@example.invalid")
    fields = {
        "full_name": "Synthetic signing patient", "date_of_birth": "1997-04-03",
        "gender": "Female", "phone": "15550483", "identifiers": [],
    }
    key = str(uuid4())
    warning = post(doctor, "/api/v1/patients/", fields, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert warning.status_code == 409
    target = post(doctor, "/api/v1/patients/", fields, format="json", HTTP_IDEMPOTENCY_KEY=key,
                  HTTP_DUPLICATE_REVIEW_TOKEN=warning["Duplicate-Review-Token"])
    assert target.status_code == 201, target.data
    target_uuid = target.data["public_uuid"]
    payload = {"source_public_uuid": source, "target_public_uuid": target_uuid, "reason": "Confirmed duplicates"}
    try:
        yield root, manager, doctor, payload
    finally:
        # Keep the temporary graph free of these test-only records.
        neo4j_session.run(
            "MATCH (:Patient {public_uuid:$uuid})<-[:TARGET_PATIENT]-(merge:PatientMerge) DETACH DELETE merge",
            uuid=target_uuid,
        ).consume()
        neo4j_session.run(
            """MATCH (:Patient {public_uuid:$uuid})-->(entry:ClinicalEntry)
               OPTIONAL MATCH (entry)-[:HAS_VERSION|HAS_ATTACHMENT]->(child)
               DETACH DELETE child, entry""",
            uuid=target_uuid,
        ).consume()
        neo4j_session.run("MATCH (p:Patient {public_uuid:$uuid}) DETACH DELETE p", uuid=target_uuid).consume()
        neo4j_session.run(
            "MATCH (:Patient {public_uuid:$uuid})-->(entry:ClinicalEntry)-[:HAS_ATTACHMENT]->(file) DETACH DELETE file",
            uuid=source,
        ).consume()


# Search this test's two matching identities through the public index.
def _search(doctor):
    reply = post(doctor, "/api/v1/patients/search/", {"full_name":"Synthetic signing patient"}, format="json")
    assert reply.status_code == 200, reply.data
    return {row["public_uuid"] for row in reply.data}


# Read the entries visible under one patient UUID.
def _timeline(doctor, uuid):
    response = doctor.get(f"/api/v1/patients/{uuid}/timeline/")
    assert response.status_code == 200, response.data
    return {row["public_uuid"] for row in response.data["entries"]}


# Ask the worker to recover operations without reissuing any API request.
def _recover():
    output = StringIO()
    call_command("recover_patient_merges", stdout=output)
    assert "Completed: 1; pending: 0" in output.getvalue()


# TC-18 and TC-20: unify the views, retain original graph ownership, and reverse.
@pytest.mark.live_databases
def test_merge_and_reverse_preserve_records(pair, neo4j_session):
    root, manager, doctor, payload = pair
    source, target = payload["source_public_uuid"], payload["target_public_uuid"]
    assert _search(doctor) == {source, target}
    first = post(doctor, f"/api/v1/patients/{source}/lab-results/", {
        "exam_date": "2026-12-01", "test_name": "Synthetic lab", "value": "3", "unit": "test",
    }, format="json")
    assert first.status_code == 201, first.data
    entry_id = first.data["public_uuid"]
    entry_path = f"/api/v1/clinical-entries/{entry_id}/"
    assert post(doctor, entry_path + "sign/", {"version_number": 1}, format="json").status_code == 200
    before = doctor.get(entry_path + "versions/").data
    file_uuid = str(uuid4())
    neo4j_session.run(
        """
        MATCH (entry:ClinicalEntry {public_uuid:$uuid})
        CREATE (entry)-[:HAS_ATTACHMENT]->(:ClinicalAttachment {uuid:$file,object_key:'synthetic/merge-test'})
        """,
        uuid=entry_id, file=file_uuid,
    ).consume()

    assert post(root, BASE, payload, format="json").status_code == 403
    assert post(manager, BASE, payload | {"target_public_uuid": source}, format="json").status_code == 422
    key = str(uuid4())
    response = post(manager, BASE, payload, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 201, response.data
    merge = response.data
    assert merge["status"] == "merged"
    assert post(manager, BASE, payload, format="json", HTTP_IDEMPOTENCY_KEY=key).data == merge
    assert post(manager, BASE, payload | {"reason": "different"}, format="json",
                HTTP_IDEMPOTENCY_KEY=key).status_code == 409
    assert post(manager, BASE, payload | {"target_public_uuid": source, "source_public_uuid": target},
                format="json").status_code == 409
    assert _search(doctor) == {target}
    for patient_uuid in (source, target):
        result = post(doctor, "/api/v1/patients/search/", {"public_uuid": patient_uuid}, format="json")
        assert [row["public_uuid"] for row in result.data] == [target]
        assert _timeline(doctor, patient_uuid) == {entry_id}
    # A missing graph projection must never serve only half of the merged record.
    neo4j_session.run("MATCH (p:Patient {public_uuid:$uuid}) SET p:MissingProjection REMOVE p:Patient",
                     uuid=source).consume()
    try:
        assert doctor.get(f"/api/v1/patients/{target}/timeline/").status_code == 503
    finally:
        neo4j_session.run("MATCH (p:MissingProjection {public_uuid:$uuid}) SET p:Patient REMOVE p:MissingProjection",
                         uuid=source).consume()
    assert doctor.get(f"/api/v1/patients/{source}/").data["public_uuid"] == source
    denied = post(doctor, f"/api/v1/patients/{source}/allergies/", ALLERGY, format="json")
    assert denied.status_code == 409
    assert denied.data["error"]["details"][0]["canonical_public_uuid"] == target
    new = post(doctor, f"/api/v1/patients/{target}/allergies/", ALLERGY, format="json")
    assert new.status_code == 201, new.data
    reverse = f"{BASE}{merge['uuid']}/reverse/"
    assert post(manager, reverse, {"reason": "Wrong pair"}, format="json").status_code == 403
    key = str(uuid4())
    undone = post(root, reverse, {"reason": "Wrong pair"}, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert undone.status_code == 200 and undone.data["status"] == "reversed", undone.data
    assert post(root, reverse, {"reason": "Wrong pair"}, format="json", HTTP_IDEMPOTENCY_KEY=key).data == undone.data
    assert _search(doctor) == {source, target}
    assert _timeline(doctor, source) == {entry_id} and _timeline(doctor, target) == {new.data["public_uuid"]}
    assert doctor.get(entry_path + "versions/").data == before
    match = neo4j_session.run(
        """MATCH (p:Patient)-->(entry:ClinicalEntry {public_uuid:$uuid})-[:HAS_ATTACHMENT]->(file)
           RETURN p.public_uuid AS patient, file.uuid AS file, file.object_key AS object_key""",
        uuid=entry_id,
    ).single(strict=True)
    assert (match["patient"], match["file"], match["object_key"]) == (source, file_uuid, "synthetic/merge-test")
    for action in ("PATIENT_MERGED", "PATIENT_MERGE_REVERSED"):
        assert len(root.get("/api/v1/audit-logs/", {"action": action}).data) == 1
    assert root.get(entry_path).status_code == 403


# TC-19 and TC-25: reject distinct records and conceal out-of-scope identities.
@pytest.mark.live_databases
def test_invalid_and_cross_facility_merge(pair, neo4j_session):
    root, manager, doctor, payload = pair
    own = post(doctor, "/api/v1/patients/", {
        "full_name": "Different synthetic person", "date_of_birth": "2012-01-03",
        "gender": "Female", "phone":"15550990",
    }, format="json")
    assert own.status_code == 201
    own_uuid = own.data["public_uuid"]
    try:
        assert post(manager, BASE, payload | {"target_public_uuid": own_uuid}, format="json").status_code == 422
        outside = _tenant(root, "Outside merge clinic")
        roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
        outsider = _facility_admin(root, roles, outside, "outside-merge-manager@example.invalid")
        reply = post(outsider, BASE, payload, format="json")
        assert reply.status_code == 404
        assert payload["source_public_uuid"] not in str(reply.data)
        assert payload["target_public_uuid"] not in str(reply.data)
    finally:
        neo4j_session.run("MATCH (p:Patient {public_uuid:$uuid}) DETACH DELETE p", uuid=own_uuid).consume()


# TC-22: fail a graph phase or the final SQL audit phase before publication.
@pytest.mark.live_databases
@pytest.mark.parametrize("stage", ["graph", "sql", "receipt"])
def test_worker_recovers_both_directions(pair, monkeypatch, stage):
    root, manager, doctor, payload = pair
    source, target = payload["source_public_uuid"], payload["target_public_uuid"]

    save = PatientMergeOperation.save

    # Fail the selected store before publishing SQL state.
    def fail(*args, **kwargs):
        if stage == "receipt" and args[0].result is None:
            return save(*args, **kwargs)
        if stage == "graph":
            raise ServiceUnavailable("Synthetic graph outage")
        raise OperationalError("Synthetic audit commit outage")

    owner, method = {
        "graph": (PatientMergeRepository, "apply"),
        "sql": (AuditRepository, "append_event"),
        "receipt": (PatientMergeOperation, "save"),
    }[stage]
    key = str(uuid4())
    with monkeypatch.context() as patch:
        patch.setattr(owner, method, fail)
        pending = post(manager, BASE, payload, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert pending.status_code == 503 and pending["Retry-After"] == "10"
    assert _search(doctor) == {source, target}
    assert post(doctor, f"/api/v1/patients/{target}/allergies/", ALLERGY, format="json").status_code == 503
    _recover()
    done = post(manager, BASE, payload, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert done.status_code == 201 and _search(doctor) == {target}
    path = f"{BASE}{done.data['uuid']}/reverse/"
    key = str(uuid4())
    with monkeypatch.context() as patch:
        patch.setattr(owner, method, fail)
        pending = post(root, path, {"reason": "Undo"}, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert pending.status_code == 503
    assert _search(doctor) == {target}
    _recover()
    assert post(root, path, {"reason": "Undo"}, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code == 200
    assert _search(doctor) == {source, target}
    for action in ("PATIENT_MERGED", "PATIENT_MERGE_REVERSED"):
        assert len(root.get("/api/v1/audit-logs/", {"action": action}).data) == 1


# A failed SQL reservation creates no graph merge and can be retried.
@pytest.mark.live_databases
def test_failed_reservation_leaves_both_identities_visible(pair, monkeypatch, neo4j_session):
    _, manager, doctor, payload = pair
    key = str(uuid4())

    # Interrupt the SQL reservation before it commits.
    def fail_reservation(*args, **kwargs):
        raise OperationalError("Synthetic registry failure")

    with monkeypatch.context() as patch:
        patch.setattr(PatientMergeService, "_reserve_merge", fail_reservation)
        assert post(manager, BASE, payload, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code == 503
    assert _search(doctor) == {payload["source_public_uuid"], payload["target_public_uuid"]}
    assert not neo4j_session.run(
        "MATCH (:Patient {public_uuid:$source})<-[:SOURCE_PATIENT]-(m:PatientMerge) RETURN m.uuid",
        source=payload["source_public_uuid"],
    ).value()
    assert post(manager, BASE, payload, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code == 201


# Two opposite concurrent requests cannot form a merge cycle.
@pytest.mark.live_databases
def test_concurrent_opposite_merges(pair):
    _, manager, doctor, payload = pair
    barrier = Barrier(2, timeout=10)
    swapped = payload | {"source_public_uuid": payload["target_public_uuid"],
                         "target_public_uuid": payload["source_public_uuid"]}

    # Submit each request in its own authenticated thread.
    def submit(request):
        client = APIClient()
        client.credentials(**manager._credentials)
        try:
            barrier.wait()
            return post(client, BASE, request, format="json").status_code
        finally:
            connections["integration"].close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(submit, [payload, swapped])) == [201, 409]
    assert len(_search(doctor)) == 1
