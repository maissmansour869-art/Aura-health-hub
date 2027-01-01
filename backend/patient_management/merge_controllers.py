"""Expose the approved merge and reversal requests."""

from django.conf import settings
from rest_framework import serializers, status
from rest_framework.response import Response

from backend.api.controllers import Sprint1View, error_body
from backend.api.serializers import InputSerializer, TextInput
from backend.aura_health_hub.errors import ServiceError
from .merge_services import PatientMergeService


class PatientMergeInput(InputSerializer):
    source_public_uuid = serializers.UUIDField()
    target_public_uuid = serializers.UUIDField()
    reason = TextInput(max_length=4000)


class PatientMergeReverseInput(InputSerializer):
    reason = TextInput(max_length=4000)


class PatientMergeView(Sprint1View):
    # Return the merge service for the current database.
    def merge_service(self):
        return PatientMergeService(using=settings.AURA_SQL_ALIAS)

    # Use the shared error envelope for merge-specific conflicts and delays.
    def handle_exception(self, exc):
        if isinstance(exc, ServiceError) and exc.code in (
            "IDEMPOTENCY_CONFLICT", "PATIENT_MERGE_CONFLICT", "PATIENT_MERGE_PENDING",
        ):
            response = Response(error_body(self.request, exc.code, str(exc), exc.details),
                                status=503 if exc.retry_after else 409)
            if exc.retry_after:
                response["Retry-After"] = str(exc.retry_after)
            return response
        return super().handle_exception(exc)


class PatientMergeController(PatientMergeView):
    # Validate a merge request and return its operation result.
    def post(self, request):
        body = self.validate(PatientMergeInput, request.data)
        item = self.merge_service().merge(
            request.user, self.public_uuid(request.headers.get("Idempotency-Key")),
            body["source_public_uuid"], body["target_public_uuid"], body["reason"], self.ip(request),
        )
        return Response(item, status=status.HTTP_201_CREATED)


class PatientMergeReverseController(PatientMergeView):
    # Validate a reversal request and return the restored merge state.
    def post(self, request, uuid):
        body = self.validate(PatientMergeReverseInput, request.data)
        return Response(self.merge_service().reverse(
            request.user, self.public_uuid(request.headers.get("Idempotency-Key")),
            self.public_uuid(uuid), body["reason"], self.ip(request),
        ))
