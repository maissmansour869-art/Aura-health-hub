"""Keep patient merge state in the owner of the SQL identity registry."""

from contextlib import contextmanager
from uuid import UUID

from django.db import transaction
from django.db.models import Q

from backend.aura_health_hub.errors import ServiceError
from .models import Patient, PatientMerge


VISIBLE_STATES = ("merged", "reverse_pending")
BUSY_STATES = ("merge_pending", "reverse_pending")


class PatientMergeRegistry:
    # Use the same SQL alias as the patient registry.
    def __init__(self, *, using):
        self.using = using
        self.merges = PatientMerge.objects.using(using)
        self.patients = Patient.objects.using(using)

    # Hold uncertain files while a merge or reversal is pending.
    def has_pending_changes(self):
        return self.merges.filter(status__in=BUSY_STATES).exists()

    # Read visible pairs in one SQL snapshot.
    def visible_pairs(self, patient_ids, tenant_id):
        return list(self.merges.filter(status__in=VISIBLE_STATES, facility_id=tenant_id).filter(
            Q(source_id__in=patient_ids) | Q(target_id__in=patient_ids)
        ).values_list("source_id", "target_id"))

    # Lock both identities in a fixed order.
    def lock_patients(self, patient_ids):
        return {p.public_uuid: p for p in self.patients.filter(public_uuid__in=patient_ids)
                .order_by("public_uuid").select_for_update()}

    # Find any merge involving one of the selected identities.
    def involving(self, patient_ids):
        return self.merges.filter(Q(source_id__in=patient_ids) | Q(target_id__in=patient_ids))

    # Refuse identity changes while a merge or reversal is being prepared.
    def require_idle(self, patient_uuid, *, error_code="SERVICE_UNAVAILABLE"):
        if self.involving([patient_uuid]).filter(status__in=BUSY_STATES).exists():
            raise ServiceError(error_code, "A patient identity change is pending.", retry_after=10)

    # Hold the patient lock until the clinical write commits in Neo4j.
    @contextmanager
    def guard_write(self, patient_uuid, tenant_id, *, allow_source=False):
        with transaction.atomic(using=self.using):
            self.lock_patients([patient_uuid])
            self.require_idle(patient_uuid, error_code="PATIENT_MERGE_PENDING")
            if not allow_source:
                pairs = self.visible_pairs([patient_uuid], tenant_id)
                for source, target in pairs:
                    if source == patient_uuid:
                        raise ServiceError("PATIENT_MERGED", "Use the target patient for new entries.", [{
                            "field": "public_uuid", "code": "canonical_patient", "canonical_public_uuid": str(target),
                        }])
            yield

    # Return the two records for clinical reading, or the original record alone.
    def clinical_ids(self, patient_uuid: UUID, tenant_id):
        for source, target in self.visible_pairs([patient_uuid], tenant_id):
            return [target, source]
        return [patient_uuid]
