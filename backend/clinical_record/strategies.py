"""Clinical entry validation strategies selected by the entry type."""

import math
from typing import Protocol

from backend.aura_health_hub.errors import ServiceError
from .serializers import (
    AllergyInput, ChronicConditionInput, EncounterInput, ImagingResultInput, LaboratoryResultInput,
)


class ValidationStrategy(Protocol):
    # Check the content and return its clinical date.
    def validate(self, payload):
        ...


class EncounterValidator:
    # Check the encounter and return its date.
    def validate(self, payload):
        serializer = EncounterInput(data=payload)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        for index, vital in enumerate(data.get("vitals", ())):
            if not math.isfinite(vital["value"]):
                raise ServiceError("VALIDATION_FAILED", "Vital value must be finite.", [f"vitals[{index}].value"])
        return data, data["encounter_date"]


class AllergyValidator:
    # Check the allergy and return its clinical date.
    def validate(self, payload):
        serializer = AllergyInput(data=payload)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return data, data["clinical_date"]


class ChronicConditionValidator:
    # Check the chronic condition and return its onset date.
    def validate(self, payload):
        serializer = ChronicConditionInput(data=payload)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return data, data["onset_date"]


# Check result data and use the examination date.
def _validate_result(serializer_class, payload, has_attachment):
    serializer = serializer_class(data=payload, context={'has_attachment': has_attachment})
    serializer.is_valid(raise_exception=True)
    content = serializer.validated_data
    if "encounter_uuid" in content:
        content["encounter_uuid"] = str(content["encounter_uuid"])
    return content, content["exam_date"]


class LaboratoryResultValidator:
    # Check a structured laboratory result.
    def validate(self, payload, *, has_attachment=False):
        return _validate_result(LaboratoryResultInput, payload, has_attachment)


class ImagingResultValidator:
    # Check a structured imaging result.
    def validate(self, payload, *, has_attachment=False):
        return _validate_result(ImagingResultInput, payload, has_attachment)


VALIDATORS: dict[str, ValidationStrategy] = {
    "encounter": EncounterValidator(),
    "allergy": AllergyValidator(),
    "chronic_condition": ChronicConditionValidator(),
    "laboratory_result": LaboratoryResultValidator(),
    "imaging_result": ImagingResultValidator(),
}
