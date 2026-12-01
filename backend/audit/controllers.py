"""Read-only controller for immutable audit events."""

from django.conf import settings
from rest_framework.response import Response

from backend.api.controllers import Sprint1View
from .serializers import AuditOutput, AuditQuery
from .services import AuditService


class AuditController(Sprint1View):
    """Read audit records within the administrator's authorized scope."""

    def get(self, request):
        """Validate optional audit filters and return the immutable event view."""
        filters = self.validate(AuditQuery, dict(request.query_params.items()))
        events = AuditService(using=settings.AURA_SQL_ALIAS).list(request.user, **filters)
        return Response(AuditOutput(events, many=True).data)
