"""Shared Sprint 1 serializer fields for strict JSON input."""

from collections.abc import Mapping

from rest_framework import serializers


class InputSerializer(serializers.Serializer):
    """Reject unknown keys instead of accepting fields outside the public contract."""

    def to_internal_value(self, data):
        """Validate the object's shape before interpreting field values."""
        if isinstance(data, Mapping):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({
                    field: ["Unexpected field."] for field in sorted(unknown)
                })
        return super().to_internal_value(data)


class TextInput(serializers.CharField):
    """Accept JSON text and reject characters unsupported by the databases."""

    def to_internal_value(self, data):
        """Prevent numeric coercion and invalid Unicode from reaching business logic."""
        if not isinstance(data, str):
            self.fail("invalid")
        try:
            data.encode("utf-8")
        except UnicodeEncodeError:
            self.fail("invalid")
        return super().to_internal_value(data)


class IntegerInput(serializers.IntegerField):
    """Accept JSON integers for policy settings and role IDs."""

    def to_internal_value(self, data):
        """Reject strings, booleans, floats, and other coerced numeric values."""
        if type(data) is not int:
            self.fail("invalid")
        return super().to_internal_value(data)
