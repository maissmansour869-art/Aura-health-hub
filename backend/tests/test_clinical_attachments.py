"""Check private medical attachments against the isolated MinIO service."""

import base64
import json
import os
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from backend.aura_health_hub.errors import ServiceError
from backend.clinical_record.attachments import ClinicalAttachmentRepository
from backend.clinical_record.storage import MinIOAdapter, ObjectStorageService
from backend.clinical_record.operation_repository import ClinicalOperationRepository
from backend.tests.clinical_requests import post
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_sprint1_api import _as_user, _facility_admin, _staff, _tenant, installation


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR42mNgAAIAAAUAAen63NgAAAAASUVORK5CYII=")
pytestmark = [
    pytest.mark.live_databases,
    pytest.mark.skipif(os.getenv("AURA_RUN_MINIO_TESTS") != "1", reason="Requires the dedicated local MinIO container"),
]


# Build one multipart request and keep its retry key across replays.
def _upload(doctor, path, body, *, key):
    return post(doctor, path, {
        "data": json.dumps(body),
        "file": SimpleUploadedFile("synthetic.png", PNG, content_type="image/png"),
    }, format="multipart", HTTP_IDEMPOTENCY_KEY=key)


# Read the private key from Neo4j without exposing it through the API.
def _stored_key(neo4j_session, uuid):
    return neo4j_session.run(
        "MATCH (file:ClinicalAttachment {uuid:$uuid}) RETURN file.object_key AS object_key", uuid=uuid,
    ).single(strict=True)["object_key"]


# Wait for signed reads on this bucket before testing Django downloads.
def _wait_for_minio(object_keys):
    from minio.error import S3Error
    from urllib3.exceptions import NewConnectionError, ProtocolError, TimeoutError

    adapter = MinIOAdapter()
    endpoint = os.environ["AURA_MINIO_ENDPOINT"]
    scheme = "https" if os.environ.get("AURA_MINIO_TLS", "true").lower() == "true" else "http"
    deadline = time.monotonic() + 25
    last_failure = "no probe completed before the deadline"
    startup_codes = {"XMinioServerNotInitialized", "XMinioIAMNotInitialized"}
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{scheme}://{endpoint}/minio/health/ready", timeout=1):
                pass
            # The ready endpoint can pass before the IAM and S3 routes accept signed requests.
            for key in object_keys:
                adapter.client.stat_object(adapter.bucket, key)
            return
        except HTTPError as exc:
            if exc.code not in {502, 503, 504}:
                raise
            last_failure = f"HTTP {exc.code} from the readiness endpoint"
        except S3Error as exc:
            if exc.code not in startup_codes:
                raise
            last_failure = exc.code
        except URLError as exc:
            if not isinstance(exc.reason, (ConnectionError, TimeoutError)):
                raise
            last_failure = type(exc.reason).__name__
        except (NewConnectionError, ProtocolError, TimeoutError, ConnectionError) as exc:
            last_failure = type(exc).__name__
        time.sleep(0.1)
    pytest.fail(f"MinIO did not become ready for signed object reads: {last_failure}")


# TC-07 and TC-08: test both upload modes, private access and a real container restart.
def test_private_attachment_survives_minio_restart(lifecycle, neo4j_session):
    root, doctor, _, patient_uuid = lifecycle
    base = f"/api/v1/patients/{patient_uuid}/"
    key = str(uuid4())
    lab = {"exam_date": "2026-12-01", "test_name": "Synthetic lab"}
    created = _upload(doctor, base + "lab-results/", lab, key=key)
    assert created.status_code == 201, created.data
    replay = _upload(doctor, base + "lab-results/", lab, key=key)
    assert replay.status_code == 201 and created.data == replay.data
    attachment = created.data["content"]["attachment_uuid"]
    object_key = _stored_key(neo4j_session, attachment)
    path = f"/api/v1/attachments/{attachment}/"
    with pytest.raises(HTTPError) as denied:
        urlopen(f"http://127.0.0.1:9000/aura-sprint2-test/{object_key}", timeout=5)
    assert denied.value.code == 403
    assert root.get(path).status_code == 403

    # An authenticated doctor from another facility cannot download the file.
    tenant = _tenant(root, "Outside attachment clinic")
    roles = {row["name"]: row["role_id"] for row in root.get("/api/v1/roles/").data}
    admin = _facility_admin(root, roles, tenant, "outside-attachment-admin@example.invalid")
    _staff(admin, roles["Doctor"], "outside-attachment-doctor@example.invalid")
    assert _as_user("outside-attachment-doctor@example.invalid").get(path).status_code == 404

    image = {"exam_date": "2026-12-01", "imaging_type": "Synthetic imaging", "findings": "Synthetic finding"}
    result = _upload(doctor, base + "imaging-results/", image, key=str(uuid4()))
    assert result.status_code == 201, result.data
    image_id = result.data["content"]["attachment_uuid"]
    image_key = _stored_key(neo4j_session, image_id)
    container = _test_container()
    for _ in range(3):
        subprocess.run(["docker", "restart", container], check=True, timeout=60, capture_output=True)
        _wait_for_minio((object_key, image_key))
        for attachment_url in (path, f"/api/v1/attachments/{image_id}/"):
            download = doctor.get(attachment_url)
            assert download.status_code == 200, download.data
            assert b"".join(download.streaming_content) == PNG
            download.close()
    assert root.get("/api/v1/audit-logs/", {"action": "VIEW_CLINICAL_ATTACHMENT"}).data


# TC-09: fail storage or metadata writing and ensure the result can be retried.
def test_attachment_failure_has_no_visible_result(lifecycle, neo4j_session, monkeypatch):
    _, doctor, _, patient_uuid = lifecycle
    base = f"/api/v1/patients/{patient_uuid}/"
    body = {"exam_date": "2026-12-01", "test_name": "Synthetic lab"}
    key = str(uuid4())

    # Fail before any object can be stored.
    def storage_failure(*args, **kwargs):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic storage failure.")

    # Fail the graph transaction while writing metadata, before the upload.
    def graph_failure(*args, **kwargs):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic graph metadata failure.")

    for kind, method, failure in (
        (ObjectStorageService, "put", storage_failure),
        (ClinicalAttachmentRepository, "save", graph_failure),
    ):
        with monkeypatch.context() as context:
            context.setattr(kind, method, failure)
            failed = _upload(doctor, base + "lab-results/", body, key=key)
        assert failed.status_code == 503
        assert doctor.get(base + "timeline/").data["entries"] == []
    # Abort Neo4j after MinIO received the bytes but before the graph commit.
    def abort_after_upload(self, tx, operation):
        raise ServiceError("SERVICE_UNAVAILABLE", "Synthetic failure before the graph commit.")

    with monkeypatch.context() as context:
        context.setattr(ClinicalOperationRepository, "_result", abort_after_upload)
        failed = _upload(doctor, base + "lab-results/", body, key=key)
    assert failed.status_code == 503
    assert doctor.get(base + "timeline/").data["entries"] == []

    # The same request reuses the object key and commits one visible result.
    retried = _upload(doctor, base + "lab-results/", body, key=key)
    assert retried.status_code == 201, retried.data
    assert len(doctor.get(base + "timeline/").data["entries"]) == 1
    attachment = retried.data["content"]["attachment_uuid"]
    assert _stored_key(neo4j_session, attachment) == f"clinical/{attachment}"


# Limit service interruptions to the dedicated test container.
def _test_container():
    container = "aura-sprint2-minio"
    owner = subprocess.check_output(
        ["docker", "inspect", "--format", '{{index .Config.Labels "aura.scope"}}', container], text=True,
    ).strip()
    assert owner == "sprint2-isolated"
    return container


# TC-09: exercise the real adapter while MinIO is offline and after it returns.
def test_django_handles_minio_outage(lifecycle, neo4j_session):
    root, doctor, _, patient_uuid = lifecycle
    path = f"/api/v1/patients/{patient_uuid}/lab-results/"
    body = {"exam_date": "2026-12-01", "test_name": "Synthetic outage test"}
    existing = _upload(doctor, path, body, key=str(uuid4()))
    assert existing.status_code == 201, existing.data
    attachment = existing.data["content"]["attachment_uuid"]
    download_url = f"/api/v1/attachments/{attachment}/"
    object_key = _stored_key(neo4j_session, attachment)
    retry_key = str(uuid4())
    timeline = f"/api/v1/patients/{patient_uuid}/timeline/"
    container = _test_container()
    try:
        subprocess.run(["docker", "stop", container], check=True, timeout=60, capture_output=True)
        for response in (doctor.get(download_url), _upload(doctor, path, body, key=retry_key)):
            assert response.status_code == 503, response.data
            assert response.data["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert len(doctor.get(timeline).data["entries"]) == 1
        assert not root.get("/api/v1/audit-logs/", {"action": "VIEW_CLINICAL_ATTACHMENT"}).data
    finally:
        subprocess.run(["docker", "start", container], check=True, timeout=60, capture_output=True)
    _wait_for_minio((object_key,))
    created = _upload(doctor, path, body, key=retry_key)
    assert created.status_code == 201, created.data
    replay = _upload(doctor, path, body, key=retry_key)
    assert replay.status_code == 201 and replay.data == created.data
    assert len(doctor.get(timeline).data["entries"]) == 2
    new_id = created.data["content"]["attachment_uuid"]
    assert new_id != attachment
    for uuid in (attachment, new_id):
        response = doctor.get(f"/api/v1/attachments/{uuid}/")
        assert response.status_code == 200, response.data
        assert b"".join(response.streaming_content) == PNG
        response.close()
    assert len(root.get("/api/v1/audit-logs/", {"action": "CREATE_CLINICAL_ENTRY"}).data) == 2
