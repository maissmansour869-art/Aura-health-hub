"""Record immutable events and scope audit queries to the requesting administrator."""

from typing import Protocol

from django.db import DEFAULT_DB_ALIAS

from backend.access_control.permissions import Permission
from backend.access_control.services import AccessService
from .repositories import AuditRepository


class IAudit(Protocol):
    """Append-only audit recording and authorized query interface."""

    def record(self, action, entity, entity_id, ip_address, *, user=None, outcome="Success"):
        """Append a business event for the selected resource."""
        ...

    def list(self, actor, **filters):
        """Query events in the administrator's scope."""
        ...


class AuditService(IAudit):
    """Audit service boundary used by authentication and patient operations."""

    def __init__(self, *, using=DEFAULT_DB_ALIAS):
        """Bind the audit repository and authorization service to the configured SQL alias."""
        self.repository = AuditRepository(using=using)
        self.access = AccessService(using=using)

    def record(self, action, entity, entity_id, ip_address, *, user=None, outcome="Success"):
        """Log actor and resource identifiers without credentials or search terms."""
        return self.repository.append_event(
            tenant_id=user.tenant_id if user else None, user_id=user.pk if user else None,
            action=action, entity=entity, entity_id=str(entity_id), outcome=outcome,
            ip_address=ip_address,
        )

    def list(self, actor, **filters):
        """Authorize the audit query before the repository reads any events."""
        scope = self.access.admin_scope(actor, Permission.READ_AUDIT_LOGS)
        return self.repository.list_events(tenant_id=scope, **filters)
