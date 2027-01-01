"""Validate attachment uploads and store their graph metadata."""
import json
from hashlib import sha256
from pathlib import PurePosixPath

from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import graph_session


MAX_FILE_SIZE = 10 * 1024 * 1024
FILE_SIGNATURES = {"application/pdf": b"%PDF-", "image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}


# Check the size and file header and calculate a digest for safe retries.
def read_upload(file):
    signature = FILE_SIGNATURES.get(file.content_type)
    if not signature or not 0 < file.size <= MAX_FILE_SIZE:
        raise ServiceError("VALIDATION_FAILED", "Upload a PDF, PNG or JPEG up to 10 MiB.", ["file"])
    file.seek(0)
    if file.read(len(signature)) != signature:
        raise ServiceError("VALIDATION_FAILED", "The file content does not match its type.", ["file"])
    file.seek(0)
    digest = sha256()
    for chunk in file.chunks():
        digest.update(chunk)
    file.seek(0)
    name = PurePosixPath(file.name.replace("\\", "/")).name
    return {"file_name": name[:200], "file_size": file.size, "mime_type": file.content_type,
            "sha256": digest.hexdigest()}


class ClinicalAttachmentRepository:
    # Link the attachment to the owning result inside its transaction.
    def save(self, tx, entry_uuid, metadata):
        tx.run(
            """
            MATCH (entry:ClinicalEntry {public_uuid: $entry_uuid})
            CREATE (entry)-[:HAS_ATTACHMENT]->(attachment:ClinicalAttachment)
            SET attachment = $metadata
            """,
            entry_uuid=entry_uuid, metadata=metadata,
        ).consume()

    # Find file metadata only through a result in the current facility.
    def find(self, uuid, tenant_id):
        with graph_session() as session:
            row = session.run(
                """
                MATCH (patient:Patient)-->(entry:ClinicalEntry {tenant_id: $tenant})
                      -[:HAS_ATTACHMENT]->(attachment:ClinicalAttachment {uuid: $uuid})
                RETURN patient.public_uuid AS patient_uuid, properties(attachment) AS attachment
                """,
                tenant=tenant_id, uuid=str(uuid),
            ).single()
            return row.data() if row is not None else None

    # Read all references, including old versions and pending audit events.
    def inventory_references(self):
        protected = set()
        pending = set()
        version_keys = {}
        with graph_session() as session:
            with session.begin_transaction() as tx:
                for row in tx.run("""
                    MATCH (file:ClinicalAttachment)
                    RETURN file.uuid AS uuid, file.object_key AS object_key
                """):
                    protected.add(row["object_key"])
                    protected.add(f"clinical/{row['uuid']}")
                for row in tx.run("""
                    MATCH (version:ClinicalEntryVersion)
                    RETURN version.snapshot_json AS snapshot, version.entry_uuid AS entry
                """):
                    snapshot = json.loads(row["snapshot"])
                    if not isinstance(snapshot, dict):
                        raise ValueError("Invalid clinical snapshot.")
                    if attachment := snapshot.get("attachment_uuid"):
                        key = f"clinical/{attachment}"
                        protected.add(key)
                        version_keys.setdefault(row["entry"], set()).add(key)
                for row in tx.run("""
                    MATCH (op:ClinicalOperation) WHERE op.delivered_at IS NULL
                    OPTIONAL MATCH (entry:ClinicalEntry {public_uuid:op.entity_id})-[:HAS_ATTACHMENT]->(file)
                    RETURN file.object_key AS object_key, op.result_json AS result, op.entity_id AS entry
                """):
                    pending.update(version_keys.get(row["entry"], ()))
                    if row["object_key"]:
                        pending.add(row["object_key"])
                    if row["result"]:
                        result = json.loads(row["result"])
                        if not isinstance(result, dict):
                            raise ValueError("Invalid clinical operation.")
                        if attachment := result.get("attachment_uuid"):
                            pending.add(f"clinical/{attachment}")
        return protected, pending
