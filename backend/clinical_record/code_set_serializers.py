"""Validate reference code sets and codes."""

from rest_framework import serializers

from backend.api.serializers import InputSerializer, TextInput


class ReferenceCodeSetInput(InputSerializer):
    name = TextInput(max_length=150)
    version = TextInput(max_length=60)


class ReferenceCodeInput(InputSerializer):
    code = TextInput(max_length=100)
    display_name = TextInput(max_length=200)
    active = serializers.BooleanField()
