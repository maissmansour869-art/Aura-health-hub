"""Public filters and output for immutable audit events."""

from rest_framework import serializers

from backend.api.serializers import InputSerializer, TextInput


class AuditQuery(InputSerializer):
    """Allow optional bounded date and categorical filters in the authorized scope."""

    action = TextInput(required=False)
    entity = TextInput(required=False)
    outcome = TextInput(required=False)
    tenant_uuid = serializers.UUIDField(required=False)
    user_uuid = serializers.UUIDField(required=False)
    created_from = serializers.DateTimeField(required=False)
    created_until = serializers.DateTimeField(required=False)

    def validate(self, attrs):
        """Reject an inverted time interval."""
        start, end = attrs.get("created_from"), attrs.get("created_until")
        if start and end and start > end:
            raise serializers.ValidationError("The start must be on or before the end.")
        return attrs


class AuditOutput(serializers.Serializer):
    """Present immutable events using public identifiers for user and tenant."""

    tenant_uuid = serializers.UUIDField(source="tenant.public_uuid", allow_null=True)
    user_uuid = serializers.UUIDField(source="user.public_uuid", allow_null=True)
    action = serializers.CharField()
    entity = serializers.CharField()
    entity_id = serializers.CharField()
    outcome = serializers.CharField()
    ip_address = serializers.CharField()
    created_at = serializers.DateTimeField()
