"""TC-09: recover only newly created synthetic uploads under a shared lock."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from rest_framework.test import APIClient

from backend.aura_health_hub.errors import ServiceError
from backend.clinical_record.attachments import ClinicalAttachmentRepository
from backend.clinical_record.operation_repository import ClinicalOperationRepository
from backend.clinical_record.storage import MinIOAdapter, ObjectStorageService
from backend.clinical_record.upload_repository import UploadRepository
from backend.tests.test_clinical_attachments import PNG, _test_container, _upload, pytestmark
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_sprint1_api import installation


# Create a new upload and roll back the graph after the real MinIO write.
@pytest.fixture
def abandoned(lifecycle, neo4j_session, monkeypatch):
    _test_container()
    root, doctor, _, patient = lifecycle
    path = f"/api/v1/patients/{patient}/lab-results/"
    body = {"exam_date": "2026-12-01", "test_name": "Synthetic recovery"}
    request_key = str(uuid4())
    existing = MinIOAdapter.inventory()

    # Fail before the graph commit so no visible entry is created.
    def abort(self, tx, operation):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic failure.")

    with monkeypatch.context() as patch:
        patch.setattr(ClinicalOperationRepository, "_result", abort)
        failed = _upload(doctor, path, body, key=request_key)
    assert failed.status_code == 503
    key = neo4j_session.run("""
        MATCH (intent:ClinicalUploadIntent {request_key:$request}) RETURN intent.object_key AS key
    """, request=request_key).single(strict=True)["key"]
    assert key not in existing and key in MinIOAdapter.inventory()
    assert ObjectStorageService().get(key, len(PNG)) == PNG
    assert doctor.get(f"/api/v1/patients/{patient}/timeline/").data["entries"] == []
    yield root, doctor, path, body, request_key, key
    assert existing <= MinIOAdapter.inventory()


# Exercise the command on a single explicitly selected test key.
def _clean(key):
    output = StringIO()
    call_command("clean_clinical_attachment", key=key, min_age_hours=24, confirm=True, stdout=output)
    return output.getvalue().strip()


# Age only the synthetic intent to test the retention period without waiting.
def _age(graph, key):
    graph.run("""
        MATCH (intent:ClinicalUploadIntent {object_key:$key})
        SET intent.started_at = datetime() - duration({hours:25})
    """, key=key).consume()


# Recover after a lost confirmation and then retry the original upload.
def test_tc09_cleanup_and_replay(abandoned, neo4j_session, monkeypatch):
    root, doctor, path, body, request_key, key = abandoned
    with pytest.raises(CommandError):
        call_command("clean_clinical_attachment", key=key, min_age_hours=24)
    assert _clean(key) == "protected"
    _age(neo4j_session, key)
    original = UploadRepository.transition

    # Lose the confirmation after MinIO and the audit log have committed.
    def fail_confirmation(self, object_key, before, state):
        if state == "cleaned":
            raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic confirmation failure.")
        return original(self, object_key, before, state)

    with monkeypatch.context() as patch:
        patch.setattr(UploadRepository, "transition", fail_confirmation)
        with pytest.raises(CommandError):
            _clean(key)
    assert key not in MinIOAdapter.inventory()
    assert _clean(key) == "cleaned"
    assert _clean(key) == "protected"
    assert len(root.get("/api/v1/audit-logs/", {"action": "CLEAN_ORPHAN_ATTACHMENT"}).data) == 1
    reply = _upload(doctor, path, body, key=request_key)
    assert reply.status_code == 201
    assert _upload(doctor, path, body, key=request_key).data == reply.data
    assert _clean(key) == "protected"
    assert ObjectStorageService().get(key, len(PNG)) == PNG


# Protect an old snapshot, unknown files and failed reference checks.
def test_tc09_cleanup_protection(abandoned, neo4j_session, monkeypatch):
    _, _, _, _, _, key = abandoned
    _age(neo4j_session, key)
    # Protect a pending operation even if its clinical entry is unavailable.
    operation_id = str(uuid4())
    neo4j_session.run("""
        CREATE (:ClinicalOperation {event_id:$event, result_json:$result})
    """, event=operation_id, result='{"attachment_uuid":"' + key.split("/")[-1] + '"}').consume()
    try:
        assert _clean(key) == "protected"
    finally:
        neo4j_session.run("MATCH (op:ClinicalOperation {event_id:$event}) DELETE op", event=operation_id).consume()
    old = str(uuid4())
    neo4j_session.run("""
        CREATE (:ClinicalEntryVersion {entry_uuid:$entry, version_number:1, snapshot_json:$snapshot})
    """, entry=old, snapshot='{"attachment_uuid":"' + key.split("/")[-1] + '"}').consume()
    try:
        assert _clean(key) == "protected"
    finally:
        neo4j_session.run("MATCH (v:ClinicalEntryVersion {entry_uuid:$entry}) DELETE v", entry=old).consume()
    assert _clean("clinical/" + str(uuid5(NAMESPACE_URL, str(uuid4())))) == "protected"


    # Stop before touching the object when the graph cannot be checked.
    def unavailable(self):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic reference failure.")

    with monkeypatch.context() as patch:
        patch.setattr(ClinicalAttachmentRepository, "inventory_references", unavailable)
        with pytest.raises(CommandError):
            _clean(key)
    assert ObjectStorageService().get(key, len(PNG)) == PNG


# Race a retry against cleanup using a separate database connection.
def test_tc09_retry_blocks_cleanup(abandoned, neo4j_session, monkeypatch):
    _, doctor, path, body, request_key, key = abandoned
    _age(neo4j_session, key)
    started, release = Event(), Event()
    original = ObjectStorageService.put

    # Hold the retry at the upload boundary while its lock is active.
    def pause(self, *args):
        started.set()
        assert release.wait(25)
        return original(self, *args)

    # Authenticate with the existing test session on a separate thread.
    def retry():
        client = APIClient()
        client.credentials(**doctor._credentials)
        try:
            return _upload(client, path, body, key=request_key)
        finally:
            connections["integration"].close()

    monkeypatch.setattr(ObjectStorageService, "put", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(retry)
        try:
            assert started.wait(25)
            assert _clean(key) == "busy"
        finally:
            release.set()
        assert future.result(timeout=30).status_code == 201
    assert _clean(key) == "protected"
    assert ObjectStorageService().get(key, len(PNG)) == PNG

