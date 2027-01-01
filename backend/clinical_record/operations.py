"""Run retry-safe graph writes and deliver their audit events."""

import json
from contextlib import nullcontext

from django.db import DatabaseError
from django.utils.crypto import salted_hmac

from backend.audit.delivery import AuditDelivery
from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import GRAPH_UNAVAILABLE_ERRORS
from .operation_repository import ClinicalOperationRepository


RETRY_SECONDS = 30


class ClinicalOperations:
    # Bind audit delivery to the configured PostgreSQL alias.
    def __init__(self, *, using):
        self.repository = ClinicalOperationRepository()
        self.delivery = AuditDelivery(using=using)

    # Run a write once and return success after its audit event is saved.
    def run(self, actor, *, key, action, entity, target, payload, ip, write, guard=None):
        user = actor.user
        scope = f"{user.public_uuid}:{user.tenant_id}"
        request = json.dumps([action, str(target), payload], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        digest = salted_hmac("aura.clinical.operation", request, algorithm="sha256").hexdigest()
        event = {"user_id": user.pk, "tenant_id": user.tenant_id, "action": action, "entity": entity, "ip_address": ip}
        try:
            with guard if guard is not None else nullcontext():
                operation, result = self.repository.execute(scope, key, digest, event, write)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Clinical storage is unavailable.", retry_after=RETRY_SECONDS) from exc
        if not operation.get("delivered_at") and not self._deliver(operation):
            raise ServiceError("AUDIT_PENDING", "The change was saved. Its audit record is pending.",
                               retry_after=RETRY_SECONDS)
        return result

    # Retry a batch without needing any new client requests.
    def recover_pending(self, limit):
        delivered = failed = 0
        for event in self.repository.pending(limit):
            if self._deliver(event):
                delivered += 1
            else:
                failed += 1
        return delivered, failed

    # Append the audit row and then confirm delivery in Neo4j.
    def _deliver(self, event):
        event_id = event["event_id"]
        try:
            self.delivery.deliver(event)
            self.repository.mark_delivered(event_id)
        except (DatabaseError, *GRAPH_UNAVAILABLE_ERRORS):
            try:
                self.repository.defer(event_id, RETRY_SECONDS)
            except GRAPH_UNAVAILABLE_ERRORS:
                # The original pending event remains available when Neo4j returns.
                pass
            return False
        return True
