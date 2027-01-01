"""HTTP endpoints for the initial unified medical record workflows."""

import json
from io import BytesIO

from django.conf import settings
from django.http import FileResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.viewsets import ViewSetMixin

from backend.api.controllers import Sprint1View, error_body
from backend.aura_health_hub.errors import ServiceError
from .code_set_services import ReferenceCodeService
from .serializers import TimelineFilters
from .services import ClinicalEntryService


class ClinicalMutationView(Sprint1View):
    # Read the required retry key without changing Sprint 1 routes.
    def mutation_key(self, request):
        return self.public_uuid(request.headers.get("Idempotency-Key"))

    # Return workflow errors in the existing API format.
    def handle_exception(self, exc):
        if isinstance(exc, ServiceError):
            local_status = {
                "CLINICAL_STATE_CONFLICT": status.HTTP_409_CONFLICT,
                "IDEMPOTENCY_CONFLICT": status.HTTP_409_CONFLICT,
                "AUDIT_PENDING": status.HTTP_503_SERVICE_UNAVAILABLE,
                "PATIENT_MERGED": status.HTTP_409_CONFLICT,
                "PATIENT_MERGE_PENDING": status.HTTP_503_SERVICE_UNAVAILABLE,
            }
            if exc.code in local_status:
                response = Response(
                    error_body(self.request, exc.code, str(exc), exc.details), status=local_status[exc.code],
                )
                if exc.retry_after is not None:
                    response["Retry-After"] = str(exc.retry_after)
                return response
        return super().handle_exception(exc)


class ClinicalRecordView(ClinicalMutationView):
    # Use the clinical service for the configured database.
    def clinical(self):
        return ClinicalEntryService(using=settings.AURA_SQL_ALIAS)


class ClinicalEntryCreateController(ClinicalRecordView):
    entry_type = ""

    # Send the request to the service for this entry type.
    def post(self, request, public_uuid):
        payload, file = self.input_data(request)
        entry = self.clinical().create(
            request.user, self.public_uuid(public_uuid), self.entry_type, payload, self.ip(request),
            key=self.mutation_key(request), file=file,
        )
        return Response(entry, status=status.HTTP_201_CREATED)


    # Read JSON for the standard create routes.
    def input_data(self, request):
        return request.data, None


class ClinicalResultCreateController(ClinicalEntryCreateController):
    parser_classes = (JSONParser, MultiPartParser)

    # Read either a JSON result or a JSON part paired with one file.
    def input_data(self, request):
        if not request.content_type.startswith("multipart/form-data"):
            return super().input_data(request)
        data = request.data
        if set(data) != {"data", "file"} or len(data.getlist("data")) != 1 or len(request.FILES.getlist("file")) != 1:
            raise ServiceError("VALIDATION_FAILED", "Send one data part and one file part.", ["file"])
        try:
            payload = json.loads(data["data"])
            if not isinstance(payload, dict):
                raise ValueError("Expected an object")
        except (ValueError, TypeError) as exc:
            raise ServiceError("INVALID_REQUEST", "The data part must contain a JSON object.") from exc
        return payload, request.FILES["file"]


class ClinicalAttachmentController(ClinicalRecordView):
    # Return the private attachment as a file download.
    def get(self, request, uuid):
        metadata, content = self.clinical().retrieve_attachment(request.user, self.public_uuid(uuid), self.ip(request))
        return FileResponse(BytesIO(content), as_attachment=True, filename=metadata["file_name"],
                            content_type=metadata["mime_type"], headers={"X-Content-Type-Options": "nosniff"})


class ClinicalEntryDetailController(ClinicalRecordView):
    # Return one clinical entry visible to the current doctor.
    def get(self, request, public_uuid):
        entry = self.clinical().detail(request.user, self.public_uuid(public_uuid), self.ip(request))
        return Response(entry)


class ClinicalEntryController(ViewSetMixin, ClinicalRecordView):
    # Sign the version selected by the doctor.
    def sign(self, request, public_uuid):
        return Response(self.clinical().sign(
            request.user, self.public_uuid(public_uuid), request.data, self.ip(request),
            key=self.mutation_key(request),
        ))

    # Create an unsigned correction for a signed entry.
    def correct(self, request, public_uuid):
        return Response(self.clinical().correct(
            request.user, self.public_uuid(public_uuid), request.data, self.ip(request),
            key=self.mutation_key(request),
        ), status=status.HTTP_201_CREATED)

    # Return the versions this doctor may see.
    def versions(self, request, public_uuid):
        return Response(self.clinical().versions(request.user, self.public_uuid(public_uuid), self.ip(request)))


class MedicalSummaryController(ClinicalRecordView):
    # Return the summary that this doctor can view.
    def get(self, request, public_uuid):
        return Response(self.clinical().summary(request.user, self.public_uuid(public_uuid), self.ip(request)))


class MedicalTimelineController(ClinicalRecordView):
    # Check the filters and return the allowed timeline.
    def get(self, request, public_uuid):
        filters = self.validate(TimelineFilters, request.query_params.dict())
        if "type" in filters:
            filters["kind"] = filters.pop("type")
        return Response(self.clinical().timeline(
            request.user, self.public_uuid(public_uuid), filters, self.ip(request),
        ))


class ReferenceCodeView(ClinicalMutationView):
    # Use the catalog service with the configured SQL alias.
    def catalog(self):
        return ReferenceCodeService(using=settings.AURA_SQL_ALIAS)


class ReferenceCodeSetController(ReferenceCodeView):
    # Return the code sets available to this user.
    def get(self, request):
        return Response(self.catalog().list_sets(request.user))

    # Create a reference code set.
    def post(self, request):
        return Response(self.catalog().create_set(request.user, request.data, self.ip(request), key=self.mutation_key(request)),
                        status=status.HTTP_201_CREATED)


class ReferenceCodeSetDetailController(ReferenceCodeView):
    # Update a named reference code set.
    def patch(self, request, uuid):
        return Response(self.catalog().update_set(request.user, self.public_uuid(uuid), request.data, self.ip(request), key=self.mutation_key(request)))


class ReferenceCodeController(ReferenceCodeView):
    # Return the codes in the requested set.
    def get(self, request, uuid):
        return Response(self.catalog().list_codes(request.user, self.public_uuid(uuid)))

    # Create a code under the requested set.
    def post(self, request, uuid):
        return Response(self.catalog().create_code(request.user, self.public_uuid(uuid), request.data, self.ip(request), key=self.mutation_key(request)),
                        status=status.HTTP_201_CREATED)


class ReferenceCodeDetailController(ReferenceCodeView):
    # Update one reference code.
    def patch(self, request, uuid):
        return Response(self.catalog().update_code(request.user, self.public_uuid(uuid), request.data, self.ip(request), key=self.mutation_key(request)))
