"""Thin REST controllers for identity, tenant, staff, and session operations."""

from rest_framework import status
from rest_framework.response import Response

from backend.access_control.permissions import Permission, allows_pending_mfa
from backend.api.controllers import Sprint1View
from backend.api.serializers import InputSerializer
from .serializers import (
    AccountOutput, AccountUpdate, CurrentUserOutput, LoginInput, LoginOutput, MfaCodeInput, MfaEnrollmentOutput,
    SessionOutput, StaffInput, TenantInput, TenantOutput, TenantUpdate,
)


class LoginController(Sprint1View):
    """Verify password credentials and return an active or limited bearer token."""

    authentication_classes = ()
    permission_classes = ()
    rate_scope = "login"

    def post(self, request):
        """Start a login using only credentials from the JSON body."""
        data = self.validate(LoginInput, request.data)
        result = self.accounts().login(data["email"], data["password"], self.ip(request))
        return Response(LoginOutput(result).data)


class MfaEnrollmentController(Sprint1View):
    """Show newly enrolled TOTP material to the authenticated caller."""

    allow_pending = allows_pending_mfa(Permission.ENROLL_MFA)
    rate_scope = "mfa"

    def post(self, request):
        """Create one pending encrypted enrollment."""
        self.validate(InputSerializer, request.data)
        result = self.accounts().enroll_mfa(request.user, self.ip(request))
        return Response(MfaEnrollmentOutput(result).data, status=status.HTTP_201_CREATED)


class MfaVerificationController(Sprint1View):
    """Verify a TOTP code and replace the limited bearer token."""

    allow_pending = allows_pending_mfa(Permission.VERIFY_MFA)
    rate_scope = "mfa"

    def post(self, request):
        """Submit a code for the current limited session."""
        data = self.validate(MfaCodeInput, request.data)
        result = self.accounts().verify_mfa(request.user, data["code"], self.ip(request))
        return Response(LoginOutput(result).data)


class LogoutController(Sprint1View):
    """Revoke the current caller's session."""

    allow_pending = allows_pending_mfa(Permission.LOGOUT)

    def post(self, request):
        """Revoke the bearer token supplied in the request."""
        self.validate(InputSerializer, request.data)
        self.accounts().logout(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SessionController(Sprint1View):
    """Return active sessions for the authenticated account."""

    def get(self, request):
        """List current session activity timestamps."""
        return Response(SessionOutput(self.accounts().list_sessions(request.user), many=True).data)


class CurrentUserController(Sprint1View):
    """Expose the public identity associated with a fully authenticated session."""

    def get(self, request):
        """Serialize the caller's public identity."""
        identity = self.accounts().current_user(request.user)
        return Response(CurrentUserOutput(identity).data)


class TenantController(Sprint1View):
    """List or create facilities using the System Administrator service gate."""

    def get(self, request):
        """Return the caller's authorized tenant list."""
        return Response(TenantOutput(self.accounts().list_tenants(request.user), many=True).data)

    def post(self, request):
        """Validate a new facility and its policy values."""
        result = self.accounts().create_tenant(request.user, self.validate(TenantInput, request.data), self.ip(request))
        return Response(TenantOutput(result).data, status=status.HTTP_201_CREATED)


class TenantDetailController(Sprint1View):
    """Update a facility by public UUID."""

    def patch(self, request, public_uuid):
        """Update approved policy settings or stop access to the facility."""
        tenant_uuid = self.public_uuid(public_uuid)
        data = self.validate(TenantUpdate, request.data)
        result = self.accounts().update_tenant(request.user, tenant_uuid, data, self.ip(request))
        return Response(TenantOutput(result).data)


class StaffController(Sprint1View):
    """List or create staff accounts inside the administrator's scope."""

    def get(self, request):
        """Return scoped public account fields."""
        return Response(AccountOutput(self.accounts().list_users(request.user), many=True).data)

    def post(self, request):
        """Create a staff account from approved payload fields."""
        result = self.accounts().create_user(request.user, self.validate(StaffInput, request.data), self.ip(request))
        return Response(AccountOutput(result).data, status=status.HTTP_201_CREATED)


class StaffDetailController(Sprint1View):
    """Update an account inside the administrator's scope."""

    def patch(self, request, public_uuid):
        """Apply account edits or deactivate the account and its sessions."""
        account_uuid = self.public_uuid(public_uuid)
        data = self.validate(AccountUpdate, request.data)
        result = self.accounts().update_user(request.user, account_uuid, data, self.ip(request))
        return Response(AccountOutput(result).data)
