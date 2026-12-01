"""Opaque bearer authentication backed by the Identity & Tenant service."""

from django.conf import settings
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.services import AccountService


class BearerAuthentication(BaseAuthentication):
    """Resolve a bearer token against the persisted identity session."""

    def authenticate(self, request):
        """Validate the token and allow limited sessions only on designated routes."""
        parts = get_authorization_header(request).split()
        if not parts:
            return None
        if len(parts) != 2 or parts[0].lower() != b"bearer" or len(parts[1]) > 512:
            raise ServiceError("TOKEN_INVALID", "Invalid session token.")
        try:
            token = parts[1].decode("ascii")
        except UnicodeDecodeError as exc:
            raise ServiceError("TOKEN_INVALID", "Invalid session token.") from exc
        actor = AccountService(using=settings.AURA_SQL_ALIAS).authenticate(
            token, allow_pending=request.parser_context["view"].allow_pending,
        )
        return actor, None

    def authenticate_header(self, request):
        """Advertise the bearer scheme for missing or invalid credentials."""
        return "Bearer"
