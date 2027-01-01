"""TC-09: inspect abandoned uploads without retrying or deleting any object."""

import json
from io import BytesIO, StringIO
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError

from backend.audit.repositories import AuditRepository
from backend.aura_health_hub.errors import ServiceError
from backend.clinical_record.attachments import ClinicalAttachmentRepository
from backend.clinical_record.operation_repository import ClinicalOperationRepository
from backend.clinical_record.storage import MinIOAdapter, ObjectStorageService
from backend.tests.test_clinical_attachments import PNG, _test_container, _upload, pytestmark
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_patient_merge import BASE, pair
from backend.tests.clinical_requests import post
from backend.tests.test_sprint1_api import installation


# Read the command output without exposing any keys in test logs.
def _preview():
    output = StringIO()
    call_command("preview_clinical_attachments", stdout=output)
    return json.loads(output.getvalue())


# Leave the uploaded file in MinIO after the graph transaction rolls back.
def test_tc09_abandoned_upload(lifecycle, neo4j_session, monkeypatch):
    _test_container()
    _, doctor, _, patient = lifecycle
    path = f"/api/v1/patients/{patient}/"
    body = {"exam_date": "2026-12-01", "test_name": "Synthetic abandoned upload"}
    uploaded = []
    original = ObjectStorageService.put

    # Capture the actual key only when the real upload has succeeded.
    def capture(self, key, stream, size, mime_type):
        original(self, key, stream, size, mime_type)
        uploaded.append(key)

    # Fail after MinIO stores the object and before the Neo4j commit.
    def abort(self, tx, operation):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic graph failure")

    with monkeypatch.context() as patch:
        patch.setattr(ObjectStorageService, "put", capture)
        patch.setattr(ClinicalOperationRepository, "_result", abort)
        failed = _upload(doctor, path + "lab-results/", body, key=str(uuid4()))
    assert failed.status_code == 503 and len(uploaded) == 1
    key = uploaded[0]
    assert doctor.get(path + "timeline/").data["entries"] == []
    assert doctor.get(f"/api/v1/attachments/{key.split('/')[-1]}/").status_code == 404
    assert neo4j_session.run(
        "MATCH (a:ClinicalAttachment {object_key:$key}) RETURN count(a) AS total", key=key,
    ).single(strict=True)["total"] == 0
    before = MinIOAdapter.inventory()
    assert key in before
    for _ in range(2):
        report = _preview()
        assert key in report["possible_orphans"]
        assert report["total"] == len(before)
        assert MinIOAdapter.inventory() == before
        assert ObjectStorageService().get(key, len(PNG)) == PNG


# Preserve an active file, an old snapshot reference and a pending audit write.
def test_tc09_protected_attachments(lifecycle, neo4j_session, monkeypatch, request):
    _, doctor, _, patient = lifecycle
    path = f"/api/v1/patients/{patient}/lab-results/"
    body = {"exam_date": "2026-12-01", "test_name": "Synthetic protected result"}
    created = _upload(doctor, path, body, key=str(uuid4()))
    assert created.status_code == 201
    key = "clinical/" + created.data["content"]["attachment_uuid"]
    report = _preview()
    assert key not in report["possible_orphans"] and report["protected"] >= 1

    # Finish this test's pending audit before the temporary SQL schema is reset.
    pending_request = str(uuid4())

    # Make the pending event due and let the normal worker deliver it.
    def finish_audit():
        neo4j_session.run("""
            MATCH (op:ClinicalOperation {request_key:$key}) WHERE op.delivered_at IS NULL
            SET op.next_attempt_at = datetime()
        """, key=pending_request).consume()
        call_command("recover_clinical_audit", stdout=StringIO())
        assert neo4j_session.run("""
            MATCH (op:ClinicalOperation {request_key:$key}) RETURN op.delivered_at AS delivered
        """, key=pending_request).single(strict=True)["delivered"] is not None

    # Simulate an audit outage after the clinical write commits.
    def fail_audit(self, **kwargs):
        raise OperationalError("Synthetic audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(AuditRepository, "append_event", fail_audit)
        failed = _upload(doctor, path, body, key=pending_request)
    assert failed.status_code == 503 and failed.data["error"]["code"] == "AUDIT_PENDING"
    request.addfinalizer(finish_audit)
    pending_key = neo4j_session.run("""
        MATCH (op:ClinicalOperation), (entry:ClinicalEntry)-[:HAS_ATTACHMENT]->(a)
        WHERE op.request_key = $key AND op.delivered_at IS NULL AND entry.public_uuid = op.entity_id
        RETURN a.object_key AS key
    """, key=pending_request).single(strict=True)["key"]
    report = _preview()
    assert report["pending"] == 1 and pending_key not in report["possible_orphans"]

    # Test a historical snapshot as the only evidence for a stored object.
    historical = "clinical/" + str(uuid5(NAMESPACE_URL, str(uuid4())))
    ObjectStorageService().put(historical, BytesIO(PNG), len(PNG), "image/png")
    assert historical in _preview()["possible_orphans"]
    old_id = str(uuid4())
    neo4j_session.run("""
        CREATE (:ClinicalEntryVersion {entry_uuid:$uuid, version_number:1, snapshot_json:$snapshot})
    """, uuid=old_id, snapshot=json.dumps({"attachment_uuid": historical.split("/")[-1]})).consume()
    try:
        assert historical not in _preview()["possible_orphans"]
    finally:
        neo4j_session.run("MATCH (v:ClinicalEntryVersion {entry_uuid:$uuid}) DELETE v", uuid=old_id).consume()
    assert ObjectStorageService().get(key, len(PNG)) == PNG
    assert ObjectStorageService().get(pending_key, len(PNG)) == PNG


# Refuse to print a partial report when a required source is unavailable.
def test_tc09_incomplete_preview(lifecycle, monkeypatch):
    output = StringIO()

    # Simulate a missing graph reference scan.
    def unavailable(self):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(ClinicalAttachmentRepository, "inventory_references", unavailable)
        with pytest.raises(CommandError):
            call_command("preview_clinical_attachments", stdout=output)
    monkeypatch.delenv("AURA_MINIO_INVENTORY_ACCESS_KEY")
    with pytest.raises(CommandError):
        call_command("preview_clinical_attachments", stdout=output)
    assert output.getvalue() == ""



# Keep unconfirmed keys out of the report during a pending identity change.
def test_tc09_pending_merge(pair, monkeypatch, neo4j_session):
    _, manager, doctor, request = pair
    patient = request["source_public_uuid"]
    request_key = str(uuid4())
    existing = MinIOAdapter.inventory()

    # Create an abandoned upload before starting the pending merge.
    def abort(self, tx, operation):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic graph failure")

    with monkeypatch.context() as patch:
        patch.setattr(ClinicalOperationRepository, "_result", abort)
        failed = _upload(doctor, f"/api/v1/patients/{patient}/lab-results/", {
            "exam_date": "2026-12-01", "test_name": "Synthetic pending merge",
        }, key=request_key)
    assert failed.status_code == 503
    key = neo4j_session.run("""
        MATCH (intent:ClinicalUploadIntent {request_key:$request})
        SET intent.started_at = datetime() - duration({hours:25})
        RETURN intent.object_key AS key
    """, request=request_key).single(strict=True)["key"]
    assert key not in existing and key in _preview()["possible_orphans"]
    # Leave the merge waiting for graph recovery in the disposable database.
    def fail_graph(self, merge, operation):
        from neo4j.exceptions import ServiceUnavailable
        raise ServiceUnavailable("Synthetic graph outage")

    from backend.patient_management.merge_repositories import PatientMergeRepository
    with monkeypatch.context() as patch:
        patch.setattr(PatientMergeRepository, "apply", fail_graph)
        reply = post(manager, BASE, request, format="json")
    assert reply.status_code == 503 and reply.data["error"]["code"] == "PATIENT_MERGE_PENDING"
    report = _preview()
    assert report["possible_orphans"] == [] and report["uncertain"] > 0
    output = StringIO()
    call_command("clean_clinical_attachment", key=key, min_age_hours=24, confirm=True, stdout=output)
    assert output.getvalue().strip() == "protected"
    assert ObjectStorageService().get(key, len(PNG)) == PNG
