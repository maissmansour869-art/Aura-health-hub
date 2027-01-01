"""Deliver each pending event to the append-only SQL audit log once."""

from django.db import transaction

from .models import AuditDeliveryReceipt
from .repositories import AuditRepository


class AuditDelivery:
    # Use the same SQL database for receipts and audit rows.
    def __init__(self, *, using):
        self.using = using
        self.receipts = AuditDeliveryReceipt.objects.using(using)
        self.audit = AuditRepository(using=using)

    # Save the receipt and its audit row together.
    def deliver(self, event):
        with transaction.atomic(using=self.using):
            _, created = self.receipts.get_or_create(pk=event["event_id"])
            if created:
                self.audit.append_event(
                    tenant_id=event.get("tenant_id"), user_id=event["user_id"],
                    action=event["action"], entity=event["entity"], entity_id=event["entity_id"],
                    ip_address=event["ip_address"], outcome="Success", created_at=event["occurred_at"].to_native(),
                )
