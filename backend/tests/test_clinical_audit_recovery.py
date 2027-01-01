"""Check retry safety and recovery after a clinical write has committed."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
import os
import subprocess
import sys
from threading import Barrier
from uuid import uuid4

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import OperationalError, connections
from neo4j.exceptions import ServiceUnavailable
from rest_framework.test import APIClient

from backend.audit.models import AuditDeliveryReceipt, AuditLogEntry
from backend.audit.repositories import AuditRepository
from backend.clinical_record.operation_repository import ClinicalOperationRepository
from backend.tests.clinical_requests import post
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_sprint1_api import installation


PAYLOAD = {
    "clinical_date": "2026-12-01", "substance": "Synthetic", "reaction": "Test",
    "severity": "mild", "allergy_status": "active",
}

WORKER = """
import json, os
import django
django.setup()
from django.conf import settings
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.db.utils import ConnectionHandler
config = json.loads(os.environ.pop("AURA_DISPOSABLE_WORKER_CONFIG"))
connections.databases["integration"] = ConnectionHandler({"default": config["postgres"]}).databases["default"]
settings.AURA_SQL_ALIAS = "integration"
for key, value in config["neo4j"].items():
    setattr(settings, key, value)
settings.SECRET_KEY = config["secret_key"]
settings.AURA_AUTH_POLICY = config["auth_policy"]
if "replay" in config:
    from rest_framework.test import APIClient
    replay = config["replay"]
    client = APIClient()
    client.credentials(**replay["credentials"])
    response = client.post(
        replay["path"], replay["payload"], format="json", HTTP_IDEMPOTENCY_KEY=replay["key"],
    )
    assert response.status_code == 201 and response.data["public_uuid"] == replay["public_uuid"]
    print("Replayed the saved response.")
else:
    call_command("recover_clinical_audit")
"""


# Find the pending event only by this test's random key.
def _operation(session, key):
    row = session.run(
        "MATCH (operation:ClinicalOperation {request_key: $key}) RETURN properties(operation) AS item", key=key,
    ).single(strict=True)
    return row["item"]


# Make a deferred event due without waiting on a real timer.
def _make_due(session, key):
    session.run(
        "MATCH (operation:ClinicalOperation {request_key: $key}) SET operation.next_attempt_at = datetime()",
        key=key,
    ).consume()


# Use a fresh Django process with the same disposable stores and signing settings.
def _start_fresh_process(database_environment, *, replay=None):
    env = os.environ.copy()
    config = {
        "postgres": database_environment.postgresql, "neo4j": database_environment.neo4j,
        "secret_key": settings.SECRET_KEY, "auth_policy": settings.AURA_AUTH_POLICY,
    }
    if replay is not None:
        config["replay"] = replay
    env["AURA_DISPOSABLE_WORKER_CONFIG"] = json.dumps(config)
    result = subprocess.run(
        [sys.executable, "-B", "-c", WORKER], env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, "The fresh audit worker did not finish."
    return result.stdout


# Save the clinical write during a SQL outage and recover it without a client retry.
@pytest.mark.live_databases
def test_pending_audit_recovers_in_a_new_worker(lifecycle, neo4j_session, database_environment, monkeypatch):
    _, doctor, _, patient_uuid = lifecycle
    path = f"/api/v1/patients/{patient_uuid}/allergies/"
    key = str(uuid4())
    no_key = doctor.post(path, PAYLOAD, format="json")
    assert no_key.status_code == 400

    # Simulate PostgreSQL failing while saving the audit row.
    def fail_audit(self, **kwargs):
        raise OperationalError("Synthetic audit outage")

    with monkeypatch.context() as patch:
        patch.setattr(AuditRepository, "append_event", fail_audit)
        reply = post(doctor, path, PAYLOAD, format="json", HTTP_IDEMPOTENCY_KEY=key)
        again = post(doctor, path, PAYLOAD, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert reply.status_code == again.status_code == 503
    assert reply.data["error"]["code"] == "AUDIT_PENDING"
    assert reply["Retry-After"] == "30"
    operation = _operation(neo4j_session, key)
    assert "delivered_at" not in operation
    assert not AuditDeliveryReceipt.objects.using("integration").filter(pk=operation["event_id"]).exists()
    assert neo4j_session.run(
        "MATCH (:Patient {public_uuid:$uuid})-[:HAS_ALLERGY]->(entry) RETURN count(entry) AS count",
        uuid=patient_uuid,
    ).single()["count"] == 1
    _make_due(neo4j_session, key)
    assert "Delivered: 1" in _start_fresh_process(database_environment)
    assert "Delivered: 0" in _start_fresh_process(database_environment)
    assert _operation(neo4j_session, key)["delivered_at"]
    assert "Replayed the saved response." in _start_fresh_process(database_environment, replay={
        "credentials": doctor._credentials, "path": path, "key": key,
        "payload": PAYLOAD, "public_uuid": operation["entity_id"],
    })
    replay = post(doctor, path, PAYLOAD, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert replay.status_code == 201 and replay.data["public_uuid"] == operation["entity_id"]
    conflict = post(doctor, path, PAYLOAD | {"reaction": "Different"}, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert conflict.status_code == 409 and conflict.data["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert AuditLogEntry.objects.using("integration").filter(
        action="CREATE_CLINICAL_ENTRY", entity_id=operation["entity_id"],
    ).count() == 1


# Replaying after a lost graph confirmation must not append the SQL row again.
@pytest.mark.live_databases
def test_retry_after_audit_sql_commit(lifecycle, neo4j_session, monkeypatch):
    _, doctor, _, patient_uuid = lifecycle
    path = f"/api/v1/patients/{patient_uuid}/allergies/"
    key = str(uuid4())

    # Fail the confirmation after SQL has already saved its receipt.
    def fail_confirmation(self, event_id):
        raise ServiceUnavailable("Synthetic graph confirmation outage")

    with monkeypatch.context() as patch:
        patch.setattr(ClinicalOperationRepository, "mark_delivered", fail_confirmation)
        failed = post(doctor, path, PAYLOAD, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert failed.status_code == 503 and failed.data["error"]["code"] == "AUDIT_PENDING"
    operation = _operation(neo4j_session, key)
    assert AuditDeliveryReceipt.objects.using("integration").filter(pk=operation["event_id"]).count() == 1
    _make_due(neo4j_session, key)
    output = StringIO()
    call_command("recover_clinical_audit", stdout=output)
    assert "Delivered: 1" in output.getvalue()
    replay = post(doctor, path, PAYLOAD, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert replay.status_code == 201 and replay.data["public_uuid"] == operation["entity_id"]
    assert AuditLogEntry.objects.using("integration").filter(
        action="CREATE_CLINICAL_ENTRY", entity_id=operation["entity_id"],
    ).count() == 1


# Two requests using the same key produce one entry and one audit row.
@pytest.mark.live_databases
def test_concurrent_requests_share_the_same_result(lifecycle, neo4j_session):
    _, doctor, _, patient_uuid = lifecycle
    path = f"/api/v1/patients/{patient_uuid}/allergies/"
    key = str(uuid4())
    barrier = Barrier(2, timeout=10)

    # Give each request its own API client and SQL connection.
    def submit(_):
        client = APIClient()
        client.credentials(**doctor._credentials)
        try:
            barrier.wait()
            response = post(client, path, PAYLOAD, format="json", HTTP_IDEMPOTENCY_KEY=key)
            return response.status_code, response.data
        finally:
            connections["integration"].close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert results[0] == results[1] and results[0][0] == 201, results
    operation = _operation(neo4j_session, key)
    assert operation["entity_id"] == results[0][1]["public_uuid"]
    assert neo4j_session.run(
        "MATCH (:Patient {public_uuid:$uuid})-[:HAS_ALLERGY]->(entry) RETURN count(entry) AS count",
        uuid=patient_uuid,
    ).single()["count"] == 1
    assert AuditLogEntry.objects.using("integration").filter(
        action="CREATE_CLINICAL_ENTRY", entity_id=operation["entity_id"],
    ).count() == 1
