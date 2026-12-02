"""Thin national-index controllers delegating to Patient Management and Identity."""

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response

from backend.api.controllers import Sprint1View
from backend.identity_tenant.serializers import AccountInput, AccountOutput
from .serializers import (
    IdentifierInput,
    PatientOutput,
    RegisteredPatientOutput,
    RegistrationInput,
    SearchInput,
)
from .services import PatientIndex


class PatientSearchController(Sprint1View):
    """Search the national index for an authorized Doctor."""

    rate_scope = "search"

    def post(self, request):
        """Read search criteria from the body, never from a URL."""
        data = self.validate(SearchInput, request.data)
        matches = PatientIndex(using=settings.AURA_SQL_ALIAS).search(request.user, data, self.ip(request))
        return Response(PatientOutput(matches, many=True).data)


class PatientDetailController(Sprint1View):
    """Return the basic index record through the authorized patient boundary."""

    def get(self, request, public_uuid):
        """Resolve the public patient UUID after authentication."""
        patient_uuid = self.public_uuid(public_uuid)
        result = PatientIndex(using=settings.AURA_SQL_ALIAS).detail(request.user, patient_uuid, self.ip(request))
        return Response(PatientOutput(result).data)


class PatientRegistrationController(Sprint1View):
    """Register a patient or replay the original request using its retry key."""

    def post(self, request):
        """Validate registration input and pass it to the registry owner."""
        retry_key = self.public_uuid(request.headers.get("Idempotency-Key"))
        data = self.validate(RegistrationInput, request.data)
        identifiers = [(item["id_type"], item["id_value"]) for item in data.pop("identifiers")]
        patient_uuid = self.accounts().register_patient(
            request.user, retry_key, data, identifiers, self.ip(request),
            review_token=request.headers.get("Duplicate-Review-Token"),
        )
        payload = RegisteredPatientOutput({"public_uuid": patient_uuid}).data
        return Response(payload, status=status.HTTP_201_CREATED)


class PatientIdentifierController(Sprint1View):
    """Add a unique national-index identifier through the registry owner."""

    def post(self, request, public_uuid):
        """Validate an identifier and wait for the requested graph revision."""
        patient_uuid = self.public_uuid(public_uuid)
        data = self.validate(IdentifierInput, request.data)
        result = self.accounts().add_identifier(
            request.user, patient_uuid, data["id_type"], data["id_value"], self.ip(request),
        )
        return Response(IdentifierInput(result).data, status=status.HTTP_201_CREATED)


class PatientAccountController(Sprint1View):
    """Provision an account for a confirmed patient in authorized administrative scope."""

    def post(self, request, public_uuid):
        """Validate account credentials before delegating to Identity & Tenant."""
        patient_uuid = self.public_uuid(public_uuid)
        data = self.validate(AccountInput, request.data)
        result = self.accounts().provision_patient_account(request.user, patient_uuid, data, self.ip(request))
        return Response(AccountOutput(result).data, status=status.HTTP_201_CREATED)
