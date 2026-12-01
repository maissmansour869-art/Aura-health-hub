"""Thin REST controller for the Access Control role catalog."""

from django.conf import settings
from rest_framework.response import Response

from backend.api.controllers import Sprint1View
from .serializers import RoleOutput
from .services import AccessService


class RoleController(Sprint1View):
    """Expose the approved catalog through Access Control's service."""

    def get(self, request):
        """List the catalog available in the caller's administrative scope."""
        roles = AccessService(using=settings.AURA_SQL_ALIAS).list_roles(request.user)
        return Response(RoleOutput(roles, many=True).data)
