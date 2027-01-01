"""Coordinate clinical uploads, retries and explicit orphan recovery."""

from contextlib import contextmanager
from hashlib import sha256
import os

from django.db import connections, transaction

from backend.audit.delivery import AuditDelivery
from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.merge_registry import PatientMergeRegistry
from .attachments import ClinicalAttachmentRepository
from .inventory import AttachmentInventoryService
from .storage import ObjectStorageService
from .upload_repository import UploadRepository


class AttachmentRecoveryService:
    # Use the same SQL connection and graph as the clinical write.
    def __init__(self, *, using):
        self.using = using
        self.intents = UploadRepository()
        self.merges = PatientMergeRegistry(using=using)

    # Serialize each object across workers without blocking unrelated uploads.
    def _lock(self, key, *, wait):
        number = int.from_bytes(sha256(key.encode()).digest()[:8], "big", signed=True)
        with connections[self.using].cursor() as cursor:
            if wait:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [number])
                return True
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [number])
            return cursor.fetchone()[0]

    # Hold the object lock until the clinical graph transaction has completed.
    @contextmanager
    def upload_guard(self, patient_guard, key):
        with patient_guard:
            self._lock(key, wait=True)
            yield

    # Do not adopt a pre-existing object with no matching upload intent.
    def prepare(self, metadata, actor, key):
        object_key = metadata["object_key"]
        current = self.intents.find(object_key)
        if current is None and ObjectStorageService().exists(object_key):
            raise ServiceError("SERVICE_UNAVAILABLE", "Existing attachment needs manual review.")
        user = actor.user
        self.intents.prepare({
            "object_key": object_key, "sha256": metadata["sha256"], "file_size": metadata["file_size"],
            "scope": f"{user.public_uuid}:{user.tenant_id}", "request_key": str(key),
            "tenant_id": user.tenant_id, "user_id": user.pk,
            "bucket": os.environ["AURA_MINIO_BUCKET"], "endpoint": os.environ["AURA_MINIO_ENDPOINT"],
        })

    # Commit the upload status with the metadata and the request receipt.
    def commit(self, tx, key):
        self.intents.commit(tx, key)

    # Recheck the object and all references under the same lock as uploads.
    def clean(self, key, hours):
        if not AttachmentInventoryService._valid_key(key) or hours < 1:
            raise ValueError("A valid upload key and a positive waiting period are required.")
        with transaction.atomic(using=self.using):
            if not self._lock(key, wait=False):
                return "busy"
            row = self.intents.find(key)
            if not row or row["recorded"] or not self.intents.eligible(key, hours):
                return "protected"
            intent = row["intent"]
            if (intent["bucket"] != os.environ.get("AURA_MINIO_BUCKET")
                    or intent["endpoint"] != os.environ.get("AURA_MINIO_ENDPOINT")):
                return "protected"
            protected, pending = ClinicalAttachmentRepository().inventory_references()
            if key in protected or key in pending or self.merges.has_pending_changes():
                return "protected"
            storage = ObjectStorageService()
            present = storage.exists(key)
            if present:
                contents = storage.get(key, intent["file_size"])
                if sha256(contents).hexdigest() != intent["sha256"]:
                    return "protected"
            if intent["state"] == "prepared":
                if not present:
                    return "absent"
                intent["changed_at"] = self.intents.transition(key, "prepared", "deleting")
            if present:
                storage.remove(key)
            if storage.exists(key):
                raise ServiceError("SERVICE_UNAVAILABLE", "Attachment deletion is unconfirmed.")
            AuditDelivery(using=self.using).deliver({
                "event_id": intent["event_id"], "user_id": None, "tenant_id": intent["tenant_id"],
                "entity": "ClinicalAttachment", "entity_id": key.split("/")[-1],
                "action": "CLEAN_ORPHAN_ATTACHMENT", "ip_address": "127.0.0.1",
                "occurred_at": intent["changed_at"],
            })
        # If confirmation fails, a retry uses the same durable audit receipt.
        self.intents.transition(key, "deleting", "cleaned")
        return "cleaned"
