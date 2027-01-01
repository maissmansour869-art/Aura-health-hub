"""Request validation for clinical entries and timeline filters."""

from rest_framework import serializers

from backend.api.serializers import InputSerializer, IntegerInput, TextInput
from .graph_schema import ENTRY_TYPES


class CodedEntryInput(InputSerializer):
    code_uuids = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=50)

    # Keep UUIDs as text and reject duplicate choices.
    def validate_code_uuids(self, values):
        if len(set(values)) != len(values):
            raise serializers.ValidationError("Choose each reference code only once.")
        return [str(value) for value in values]


class VitalInput(CodedEntryInput):
    type = TextInput(max_length=100)
    value = serializers.FloatField()
    unit = TextInput(max_length=40)


class DiagnosisInput(CodedEntryInput):
    description = TextInput(max_length=500)
    diagnosis_status = TextInput(max_length=60)


class HistoryInput(InputSerializer):
    history_type = serializers.ChoiceField(choices=("family", "social"))
    description = TextInput(max_length=4000)


class ProcedureInput(CodedEntryInput):
    procedure_name = TextInput(max_length=200)
    description = TextInput(max_length=4000)
    procedure_date = serializers.DateField()


class EncounterInput(InputSerializer):
    complaint = TextInput(max_length=4000)
    treatment_plan = TextInput(max_length=4000)
    encounter_date = serializers.DateField()
    vitals = VitalInput(many=True, required=False, max_length=100)
    diagnoses = DiagnosisInput(many=True, required=False, max_length=100)
    history = HistoryInput(many=True, required=False, max_length=100)
    procedures = ProcedureInput(many=True, required=False, max_length=100)


class AllergyInput(InputSerializer):
    clinical_date = serializers.DateField()
    substance = TextInput(max_length=200)
    reaction = TextInput(max_length=500)
    severity = TextInput(max_length=60)
    allergy_status = TextInput(max_length=60)


class ChronicConditionInput(CodedEntryInput):
    condition_name = TextInput(max_length=200)
    condition_status = TextInput(max_length=60)
    onset_date = serializers.DateField()


class LaboratoryResultInput(CodedEntryInput):
    exam_date = serializers.DateField()
    test_name = TextInput(max_length=200)
    value = TextInput(max_length=500, required=False)
    unit = TextInput(max_length=80, required=False)
    reference_range = TextInput(max_length=120, required=False)
    encounter_uuid = serializers.UUIDField(required=False)


    # Require both lab fields unless the result has only a document.
    def validate(self, attrs):
        supplied = attrs.keys() & {"value", "unit"}
        if supplied != {"value", "unit"} and (supplied or not self.context.get("has_attachment")):
            raise serializers.ValidationError({"value": "Send the value and unit, or attach a document."})
        return attrs


class ImagingResultInput(CodedEntryInput):
    exam_date = serializers.DateField()
    imaging_type = TextInput(max_length=200)
    findings = TextInput(max_length=4000, required=False)
    impression = TextInput(max_length=4000, required=False)
    encounter_uuid = serializers.UUIDField(required=False)

    # Require findings or an impression for a structured imaging result.
    def validate(self, attrs):
        if not attrs.keys() & {"findings", "impression"} and not self.context.get("has_attachment"):
            raise serializers.ValidationError({"findings": "Send findings or an impression."})
        return attrs


class SignInput(InputSerializer):
    version_number = IntegerInput(min_value=1)


class CorrectionInput(InputSerializer):
    base_version_number = IntegerInput(min_value=1)
    correction_reason = TextInput(max_length=4000)
    content = serializers.DictField()


class TimelineFilters(InputSerializer):
    type = serializers.ChoiceField(choices=tuple(ENTRY_TYPES), required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    facility = serializers.IntegerField(required=False, min_value=1)

    # Reject an end date before the start date.
    def validate(self, attrs):
        if "date_from" in attrs and "date_to" in attrs and attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError({"date_to": "Must be on or after date_from."})
        return attrs
