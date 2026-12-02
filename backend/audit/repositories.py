"""Append-only Audit persistence through the ISQL boundary."""

from datetime import datetime
from uuid import UUID

from django.db import DEFAULT_DB_ALIAS

from .models import AuditLogEntry


class AuditRepository:
    """Append and query immutable audit records."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._events = AuditLogEntry.objects.using(using)

    def append_event(
        self, *, tenant_id: int | None, user_id: int | None, action: str, entity: str,
        entity_id: str, outcome: str, ip_address: str, created_at: datetime | None = None,
    ) -> AuditLogEntry:
        """Persist one immutable event with its actor, resource, and outcome."""
        fields = dict(
            tenant_id=tenant_id, user_id=user_id, action=action, entity=entity, entity_id=entity_id,
            outcome=outcome, ip_address=ip_address,
        )
        if created_at is not None:
            fields["created_at"] = created_at
        return self._events.create(**fields)

    def list_events(
        self, *, tenant_id: int | None, user_id: int | None = None, action: str | None = None,
        entity: str | None = None, entity_id: str | None = None, outcome: str | None = None,
        created_from: datetime | None = None, created_until: datetime | None = None,
        tenant_uuid: UUID | None = None, user_uuid: UUID | None = None,
    ) -> list[AuditLogEntry]:
        """Return tenant-scoped events or an explicitly authorized global view."""
        filters = {
            name: value for name, value in (
                ("tenant_id", tenant_id), ("user_id", user_id), ("action", action), ("entity", entity),
                ("entity_id", entity_id), ("outcome", outcome), ("created_at__gte", created_from),
                ("created_at__lte", created_until),
                ("tenant__public_uuid", tenant_uuid), ("user__public_uuid", user_uuid),
            ) if value is not None
        }
        return list(self._events.select_related("tenant", "user").filter(**filters).order_by("-created_at", "-pk"))
