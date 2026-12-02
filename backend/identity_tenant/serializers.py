"""Public tenant, account, session, and MFA request and response schemas."""

from rest_framework import serializers

from backend.api.serializers import InputSerializer, IntegerInput, TextInput
from .models import TenantType


class LoginInput(InputSerializer):
    """Username and password input, with credentials confined to the request body."""

    email = TextInput(max_length=254)
    password = TextInput(max_length=4096, trim_whitespace=False, write_only=True)


class SessionOutput(serializers.Serializer):
    """Current inactivity and lifetime timestamps without token or internal ID."""

    issued_at = serializers.DateTimeField()
    last_activity_at = serializers.DateTimeField()
    expires_at = serializers.DateTimeField()


class LoginOutput(SessionOutput):
    """Issued bearer token and whether the client must complete MFA."""

    issued_at = None
    last_activity_at = None
    token = serializers.CharField()
    mfa_required = serializers.BooleanField()


class CurrentUserOutput(serializers.Serializer):
    """Render the public identity supplied by the account service."""

    public_uuid = serializers.UUIDField()
    full_name = serializers.CharField(allow_null=True)
    tenant_uuid = serializers.UUIDField(allow_null=True)
    tenant_name = serializers.CharField(allow_null=True)
    tenant_type = serializers.CharField(allow_null=True)
    patient_uuid = serializers.UUIDField(allow_null=True)
    roles = serializers.ListField(child=serializers.CharField())


class MfaEnrollmentOutput(serializers.Serializer):
    """Enrollment material shown only in the one-time response."""

    secret = serializers.CharField()
    provisioning_uri = serializers.CharField()


class MfaCodeInput(InputSerializer):
    """Allow the authentication service to count submitted invalid codes."""

    code = TextInput(allow_blank=True, max_length=50, trim_whitespace=False, write_only=True)


class TenantInput(InputSerializer):
    """Required facility attributes and policy thresholds for create."""

    name = TextInput()
    tenant_type = serializers.ChoiceField(choices=TenantType.values)
    session_timeout_min = IntegerInput(min_value=1, max_value=2147483647)
    max_failed_attempts = IntegerInput(min_value=1, max_value=2147483647)


class TenantUpdate(InputSerializer):
    """Mutable tenant policy thresholds and lifecycle status."""

    status = serializers.ChoiceField(choices=["Suspended", "Archived"], required=False)
    session_timeout_min = IntegerInput(min_value=1, max_value=2147483647, required=False)
    max_failed_attempts = IntegerInput(min_value=1, max_value=2147483647, required=False)


class TenantOutput(serializers.Serializer):
    """Tenant UUID, operating status, and configured policy values."""

    public_uuid = serializers.UUIDField()
    name = serializers.CharField()
    tenant_type = serializers.CharField()
    status = serializers.CharField()
    session_timeout_min = serializers.IntegerField()
    max_failed_attempts = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class AccountInput(InputSerializer):
    """Minimal account credentials for staff creation or patient provisioning."""

    email = serializers.EmailField(max_length=254)
    password = TextInput(max_length=4096, trim_whitespace=False, write_only=True)


class StaffInput(AccountInput):
    """Staff credentials with an authorized role assignment and optional tenant UUID."""

    full_name = TextInput(required=False, allow_null=True)
    tenant_uuid = serializers.UUIDField(required=False)
    role_ids = serializers.ListField(
        child=IntegerInput(min_value=1, max_value=2147483647), allow_empty=False,
    )


class AccountUpdate(InputSerializer):
    """Only approved account attributes and deactivation may be patched."""

    email = serializers.EmailField(max_length=254, required=False)
    full_name = TextInput(required=False, allow_null=True)
    status = serializers.ChoiceField(choices=["Inactive"], required=False)


class AccountOutput(serializers.Serializer):
    """Public account fields, excluding credentials and internal SQL keys."""

    public_uuid = serializers.UUIDField()
    tenant_uuid = serializers.UUIDField(source="tenant.public_uuid", allow_null=True)
    patient_uuid = serializers.UUIDField(source="patient.public_uuid", allow_null=True)
    full_name = serializers.CharField(allow_null=True)
    email = serializers.EmailField()
    status = serializers.CharField()
    created_at = serializers.DateTimeField()
