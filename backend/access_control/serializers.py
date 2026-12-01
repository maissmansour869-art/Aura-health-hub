"""Public serialization for the available role catalog."""

from rest_framework import serializers


class RoleOutput(serializers.Serializer):
    """Role catalog identifier and approved display name."""

    role_id = serializers.IntegerField()
    name = serializers.CharField()
