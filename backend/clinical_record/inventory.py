"""Review private attachment keys without changing any store."""

from typing import Protocol
from uuid import UUID

from backend.identity_tenant.merge_registry import PatientMergeRegistry
from .attachments import ClinicalAttachmentRepository
from .storage import MinIOAdapter


class AttachmentInventoryPort(Protocol):
    # Return only the names of stored clinical files.
    def inventory(self) -> set[str]: ...


class AttachmentInventoryService:
    # Use the same identity registry as the clinical write path.
    def __init__(self, *, using, storage: AttachmentInventoryPort = MinIOAdapter):
        self.storage = storage
        self.merges = PatientMergeRegistry(using=using)

    # Report possible orphans only when the key is valid and no reference is visible.
    def preview(self):
        keys = self.storage.inventory()
        protected, pending = ClinicalAttachmentRepository().inventory_references()
        busy = self.merges.has_pending_changes()
        report = {"total": len(keys), "protected": 0, "pending": 0, "uncertain": 0, "possible_orphans": []}
        for key in sorted(keys):
            if key in pending:
                report["pending"] += 1
            elif key in protected:
                report["protected"] += 1
            elif busy or not self._valid_key(key):
                report["uncertain"] += 1
            else:
                report["possible_orphans"].append(key)
        return report

    # Keep unfamiliar object names out of the candidate list.
    @staticmethod
    def _valid_key(key):
        try:
            identifier = UUID(key.removeprefix("clinical/"))
        except ValueError:
            return False
        return key == f"clinical/{identifier}" and identifier.version == 5
