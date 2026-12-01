"""Public patient-index payloads and validation for graph search criteria."""

from rest_framework import serializers

from backend.api.serializers import InputSerializer, TextInput


class PhoneInput(TextInput):
    """Require a phone number while accepting international and local formatting."""

    def to_internal_value(self, data):
        """Reject text with no digits without imposing a national numbering plan."""
        value = super().to_internal_value(data)
        if not any(character.isdecimal() for character in value):
            self.fail("invalid")
        return value


class SearchInput(InputSerializer):
    """Permit only the documented index filters and complete identifier pairs."""

    public_uuid = serializers.UUIDField(required=False)
    full_name = TextInput(required=False)
    date_of_birth = serializers.DateField(required=False)
    phone = PhoneInput(required=False)
    id_type = TextInput(required=False)
    id_value = TextInput(required=False)

    def validate(self, attrs):
        """Ensure filters are present and identifier type and value travel together."""
        if not attrs:
            raise serializers.ValidationError("Supply at least one search criterion.")
        if ("id_type" in attrs) != ("id_value" in attrs):
            raise serializers.ValidationError("Supply both identifier type and value.")
        return attrs


class PatientOutput(serializers.Serializer):
    """Basic index fields allowed in Sprint 1, excluding internal ownership keys."""

    public_uuid = serializers.UUIDField()
    full_name = serializers.CharField()
    date_of_birth = serializers.DateField()
    gender = serializers.CharField()
    phone = serializers.CharField()


class IdentifierInput(InputSerializer):
    """One identifier pair in a registration or identifier addition."""

    id_type = TextInput()
    id_value = TextInput()


class RegistrationInput(InputSerializer):
    """Demographics and any supplied identifier pairs for a new patient."""

    full_name = TextInput()
    date_of_birth = serializers.DateField()
    gender = TextInput()
    phone = PhoneInput()
    identifiers = IdentifierInput(many=True, required=False, default=list)


class RegisteredPatientOutput(serializers.Serializer):
    """The stable public UUID returned for a new or replayed registration."""

    public_uuid = serializers.UUIDField()
