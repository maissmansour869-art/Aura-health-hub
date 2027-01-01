"""TC-21 / FR-09 / SYS-06: undo the link created by an incorrect patient merge."""

import json
import zlib
from hashlib import sha256
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile

from backend.clinical_record.storage import MinIOAdapter
from backend.tests.clinical_requests import post
from backend.tests.test_clinical_attachments import PNG, _test_container, pytestmark
from backend.tests.test_clinical_lifecycle import lifecycle
from backend.tests.test_patient_merge import ALLERGY, BASE, _search, _timeline, pair
from backend.tests.test_sprint1_api import installation


# Add a text chunk to distinguish the second valid PNG from the first.
def _target_png():
    chunk = b"tEXtComment\x00Synthetic target"
    return PNG[:-12] + (len(chunk) - 4).to_bytes(4, "big") + chunk + zlib.crc32(chunk).to_bytes(4, "big") + PNG[-12:]


# Upload and sign one result for each synthetic person.
def _signed_result(doctor, patient, label, content, mime):
    body = {"exam_date": "2026-12-01", "test_name": label, "value": "3", "unit": "test"}
    result = post(doctor, f"/api/v1/patients/{patient}/lab-results/", {
        "data": json.dumps(body),
        "file": SimpleUploadedFile(label, content, content_type=mime),
    }, format="multipart")
    assert result.status_code == 201, result.data
    entry = result.data["public_uuid"]
    signed = post(doctor, f"/api/v1/clinical-entries/{entry}/sign/", {"version_number": 1}, format="json")
    assert signed.status_code == 200 and signed.data["status"] == "signed"
    return entry, result.data["content"]["attachment_uuid"]


# Compare the original owner, source, versions and actual stored bytes.
def _snapshot(doctor, graph, storage, patient, entry, attachment, expected):
    path = f"/api/v1/clinical-entries/{entry}/"
    detail = doctor.get(path)
    versions = doctor.get(path + "versions/")
    assert detail.status_code == versions.status_code == 200
    assert detail.data["content"]["attachment_uuid"] == attachment
    assert versions.data[0]["status"] == "signed"
    row = graph.run("""
        MATCH (p:Patient)-[ownership]->(e:ClinicalEntry {public_uuid:$entry})
              -[:HAS_ATTACHMENT]->(a:ClinicalAttachment {uuid:$attachment})
        RETURN p.public_uuid AS owner, type(ownership) AS relation,
               properties(e) AS entry, properties(a) AS attachment
    """, entry=entry, attachment=attachment).single(strict=True).data()
    assert row["owner"] == patient
    metadata = row["attachment"]
    assert metadata["sha256"] == sha256(expected).hexdigest()
    stored = storage.get(metadata["object_key"])
    try:
        assert stored.read() == expected
    finally:
        stored.close()
        stored.release_conn()
    download = doctor.get(f"/api/v1/attachments/{attachment}/")
    assert download.status_code == 200
    assert b"".join(download.streaming_content) == expected
    download.close()
    return detail.data, versions.data, row


# Read the audit history through the administrator's API.
def _audit(root):
    reply = root.get("/api/v1/audit-logs/")
    assert reply.status_code == 200
    return reply.data


# Treat matching identity fields as a false match between two different people.
def test_tc21_reverse_incorrect_merge_link(pair, neo4j_session):
    _test_container()
    root, manager, doctor, request = pair
    source, target = request["source_public_uuid"], request["target_public_uuid"]
    storage = MinIOAdapter()
    assert storage.bucket == "aura-sprint2-test"
    records = {}
    for patient, label, data, mime in (
        (source, "source.png", PNG, "image/png"),
        (target, "target.png", _target_png(), "image/png"),
    ):
        entry, attachment = _signed_result(doctor, patient, label, data, mime)
        records[patient] = (entry, attachment, data)
    assert _search(doctor) == {source, target}
    before = {p: _snapshot(doctor, neo4j_session, storage, p, *record) for p, record in records.items()}
    for patient, record in records.items():
        assert _timeline(doctor, patient) == {record[0]}
    history = _audit(root)
    merged = post(manager, BASE, request, format="json")
    assert merged.status_code == 201 and merged.data["status"] == "merged"
    merge_id = merged.data["uuid"]
    assert _search(doctor) == {target}
    for patient in records:
        assert _timeline(doctor, patient) == {record[0] for record in records.values()}
    added = post(doctor, f"/api/v1/patients/{target}/allergies/", ALLERGY, format="json")
    assert added.status_code == 201
    reverse = f"{BASE}{merge_id}/reverse/"
    reason = {"reason": "Two different people with matching identity fields"}
    assert post(manager, reverse, reason, format="json").status_code == 403
    result = post(root, reverse, reason, format="json")
    assert result.status_code == 200 and result.data["status"] == "reversed"
    assert _search(doctor) == {source, target}
    assert _timeline(doctor, source) == {records[source][0]}
    assert _timeline(doctor, target) == {records[target][0], added.data["public_uuid"]}
    for patient, record in records.items():
        assert _snapshot(doctor, neo4j_session, storage, patient, *record) == before[patient]
        assert root.get(f"/api/v1/attachments/{record[1]}/").status_code == 403
        assert root.get(f"/api/v1/clinical-entries/{record[0]}/").status_code == 403
    link = neo4j_session.run("""
        MATCH (m:PatientMerge {uuid:$id})-[:SOURCE_PATIENT]->(s:Patient),
              (m)-[:TARGET_PATIENT]->(t:Patient)
        RETURN m.status, s.public_uuid, t.public_uuid
    """, id=merge_id).single(strict=True)
    assert tuple(link) == ("reversed", source, target)
    events = _audit(root)
    assert all(event in events for event in history)
    for action, actor in (("PATIENT_MERGED", manager), ("PATIENT_MERGE_REVERSED", root)):
        matches = [event for event in events if event["action"] == action and event["entity_id"] == merge_id]
        assert len(matches) == 1
        assert matches[0]["user_uuid"] == actor.get("/api/v1/auth/me/").data["public_uuid"]
        assert matches[0]["outcome"] == "Success"

