"""Authorize patient merges and publish them after graph and audit confirmation."""

import json

from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from backend.access_control.permissions import SYSTEM_ADMIN, TENANT_ADMIN
from backend.access_control.services import AccessService
from backend.audit.repositories import AuditRepository
from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.merge_registry import PatientMergeRegistry
from backend.identity_tenant.models import PatientMerge, PatientMergeOperation, UserAccount
from backend.infrastructure.neo4j import GRAPH_UNAVAILABLE_ERRORS
from .merge_repositories import PatientMergeRepository


class PatientMergeService:
    # Bind the patient registry and audit log to the selected SQL alias.
    def __init__(self, *, using):
        self.using = using
        self.access = AccessService(using=using)
        self.registry = PatientMergeRegistry(using=using)
        self.operations = PatientMergeOperation.objects.using(using)
        self.merges = PatientMerge.objects.using(using)
        self.audit = AuditRepository(using=using)
        self.graph = PatientMergeRepository()

    # Start a merge only for a facility administrator.
    def merge(self, actor, key, source, target, reason, ip):
        self.access.require(actor, TENANT_ADMIN)
        facility = self.access.facility(actor)
        operation = self._accept(actor, key, "merge", [str(source), str(target), reason],
                                 reason, ip, facility, source=source, target=target)
        return self.advance(operation)

    # Start a reversal only for a system administrator.
    def reverse(self, actor, key, merge_uuid, reason, ip):
        self.access.require(actor, SYSTEM_ADMIN)
        operation = self._accept(actor, key, "reverse", [str(merge_uuid), reason], reason, ip, None,
                                 merge_uuid=merge_uuid)
        return self.advance(operation)

    # Reserve one request and keep it available after a process restart.
    def _accept(self, actor, key, action, payload, reason, ip, facility, **target):
        digest = salted_hmac("aura.patient.merge", json.dumps([action, payload]), algorithm="sha256").hexdigest()
        with transaction.atomic(using=self.using):
            UserAccount.objects.using(self.using).select_for_update(no_key=True).get(pk=actor.user.pk)
            existing = self.operations.select_related("merge").filter(actor_id=actor.user.pk, key=key).first()
            if existing is not None:
                if facility is not None and existing.merge.facility_id != facility:
                    raise ServiceError("NOT_FOUND", "Patient records not found.")
                if existing.digest != digest:
                    raise ServiceError("IDEMPOTENCY_CONFLICT", "Use a different key for a different request.")
                return existing.uuid
            if action == "merge":
                merge = self._reserve_merge(facility, target["source"], target["target"], reason)
            else:
                merge = self._reserve_reverse(target["merge_uuid"])
            return self.operations.create(
                key=key, actor_id=actor.user.pk, action=action, digest=digest, merge=merge,
                reason=reason, ip_address=ip, accepted_at=timezone.now(),
            ).uuid

    # Check both identities and reject any overlapping open or active merge.
    def _reserve_merge(self, facility, source, target, reason):
        patients = self.registry.lock_patients([source, target])
        if any(uuid not in patients or patients[uuid].created_by_tenant_id != facility for uuid in (source, target)):
            raise ServiceError("NOT_FOUND", "Patient records not found.")
        if source == target:
            raise ServiceError("VALIDATION_FAILED", "Choose two different patient records.")
        if self.registry.involving([source, target]).exclude(status="reversed").exists():
            raise ServiceError("PATIENT_MERGE_CONFLICT", "A selected identity already has an open or active merge.")
        first, second = patients[source], patients[target]
        self._check_duplicate(first, second)
        return self.merges.create(
            source_id=source, target_id=target, facility_id=facility, reason=reason, status="merge_pending",
            change_manifest_json=json.dumps({
                "source_public_uuid": str(source), "target_public_uuid": str(target),
                "source_revision": first.graph_revision, "target_revision": second.graph_revision,
                "ownership_changes": [],
            }),
        )

    # Require matching identity evidence and protect separate patient accounts.
    def _check_duplicate(self, first, second):
        for patient in (first, second):
            if patient.graph_synced_revision != patient.graph_revision:
                raise ServiceError("SERVICE_UNAVAILABLE", "A patient identity has not finished syncing.")
        # Compare the same identity fields for both records.
        def evidence(patient):
            return (" ".join(patient.full_name.casefold().split()), patient.date_of_birth, patient.phone)

        if evidence(first) != evidence(second) or not first.phone:
            raise ServiceError("VALIDATION_FAILED", "The matching identity details are insufficient.")
        if UserAccount.objects.using(self.using).filter(patient_id__in=[first.pk, second.pk]).count() > 1:
            raise ServiceError("PATIENT_MERGE_CONFLICT", "Both identities have separate patient accounts.")
        first_ids = set(first.identifiers.values_list("id_type", flat=True))
        second_ids = set(second.identifiers.values_list("id_type", flat=True))
        if first_ids & second_ids:
            raise ServiceError("VALIDATION_FAILED", "The identities have conflicting identifiers.")

    # Hold both identities before accepting a reversal of a published merge.
    def _reserve_reverse(self, merge_uuid):
        merge = self.merges.filter(pk=merge_uuid).first()
        if merge is None:
            raise ServiceError("NOT_FOUND", "Patient merge not found.")
        self.registry.lock_patients([merge.source_id, merge.target_id])
        merge.refresh_from_db(using=self.using)
        if merge.status != "merged":
            raise ServiceError("PATIENT_MERGE_CONFLICT", "Only a completed merge can be reversed.")
        merge.status = "reverse_pending"
        merge.save(using=self.using, update_fields=["status"])
        return merge

    # Retry a saved operation and keep its failure separate from the API receipt.
    def advance(self, operation_uuid):
        try:
            return self._publish(operation_uuid)
        except (DatabaseError, *GRAPH_UNAVAILABLE_ERRORS) as exc:
            raise ServiceError("PATIENT_MERGE_PENDING", "The patient change is awaiting confirmation.",
                               retry_after=10) from exc

    # Confirm the graph, append the audit event, and publish in SQL together.
    def _publish(self, operation_uuid):
        with transaction.atomic(using=self.using):
            operation = self.operations.select_for_update().get(pk=operation_uuid)
            if operation.result is not None:
                return operation.result
            merge = self.merges.get(pk=operation.merge_id)
            self.registry.lock_patients([merge.source_id, merge.target_id])
            self.graph.apply(merge, operation)
            if operation.action == "merge":
                merge.status, merge.merged_at = "merged", operation.accepted_at
                audit_action = "PATIENT_MERGED"
            else:
                merge.status, merge.reversed_at = "reversed", operation.accepted_at
                audit_action = "PATIENT_MERGE_REVERSED"
            self.audit.append_event(
                tenant_id=merge.facility_id, user_id=operation.actor_id, action=audit_action, entity="PatientMerge",
                entity_id=str(merge.uuid), outcome="Success", ip_address=operation.ip_address,
                created_at=operation.accepted_at,
            )
            merge.save(using=self.using, update_fields=["status", "merged_at", "reversed_at"])
            operation.result = {
                "uuid": str(merge.uuid), "source_public_uuid": str(merge.source_id),
                "target_public_uuid": str(merge.target_id), "status": merge.status,
                "merged_at": merge.merged_at.isoformat() if merge.merged_at else None,
                "reversed_at": merge.reversed_at.isoformat() if merge.reversed_at else None,
            }
            operation.save(using=self.using, update_fields=["result"])
            return operation.result

    # Resume pending operations without an API client.
    def recover_pending(self):
        completed = pending = 0
        for operation_id in self.operations.filter(result__isnull=True).order_by("accepted_at").values_list("pk", flat=True):
            try:
                self.advance(operation_id)
                completed += 1
            except ServiceError as exc:
                if exc.code != "PATIENT_MERGE_PENDING":
                    raise
                pending += 1
        return completed, pending
