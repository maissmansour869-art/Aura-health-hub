"""The Sprint 1 append-only audit records."""

from django.db import models
from django.utils import timezone


class AuditLogEntry(models.Model):
    """Store one append-only record for an audited action."""
    audit_id = models.AutoField(primary_key=True)
    tenant = models.ForeignKey(
        "identity_tenant.Tenant", on_delete=models.PROTECT, null=True, blank=True, db_index=False
    )
    user = models.ForeignKey(
        "identity_tenant.UserAccount", on_delete=models.PROTECT, null=True, blank=True
    )
    action = models.TextField()
    entity = models.TextField()
    entity_id = models.TextField()
    outcome = models.TextField()
    ip_address = models.TextField()
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "audit_log_entry"
        indexes = [
            models.Index(fields=["-created_at"], name="audit_created_idx"),
            models.Index(fields=["tenant", "-created_at"], name="audit_tenant_created_idx"),
        ]
