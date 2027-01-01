"""Additive Neo4j schema for the first Clinical Record Management slice."""

ENTRY_TYPES = {
    "encounter": ("Encounter", "HAS_ENCOUNTER"),
    "allergy": ("Allergy", "HAS_ALLERGY"),
    "chronic_condition": ("ChronicCondition", "HAS_CONDITION"),
    "vital_sign": ("VitalSign", "HAS_VITAL_SIGN"),
    "diagnosis": ("Diagnosis", "HAS_DIAGNOSIS"),
    "medical_history": ("MedicalHistory", "HAS_HISTORY"),
    "medical_procedure": ("MedicalProcedure", "HAS_PROCEDURE"),
    "laboratory_result": ("LaboratoryResult", "HAS_LAB_RESULT"),
    "imaging_result": ("ImagingResult", "HAS_IMAGING_RESULT"),
}

ENCOUNTER_CHILDREN = {
    "vitals": ("vital_sign", None),
    "diagnoses": ("diagnosis", None),
    "history": ("medical_history", None),
    "procedures": ("medical_procedure", "procedure_date"),
}

ENCOUNTER_SECTION_TYPES = tuple(kind for kind, _ in ENCOUNTER_CHILDREN.values())
RESULT_TYPES = frozenset({"laboratory_result", "imaging_result"})

CODED_ENTRY_TYPES = frozenset({
    "diagnosis", "chronic_condition", "laboratory_result", "vital_sign", "medical_procedure", "imaging_result",
})

SCHEMA_STATEMENTS = (
    "CREATE CONSTRAINT patient_merge_uuid_unique IF NOT EXISTS "
    "FOR (merge:PatientMerge) REQUIRE merge.uuid IS UNIQUE",
    "CREATE CONSTRAINT clinical_upload_intent_key_unique IF NOT EXISTS "
    "FOR (intent:ClinicalUploadIntent) REQUIRE intent.object_key IS UNIQUE",
    "CREATE CONSTRAINT clinical_attachment_uuid_unique IF NOT EXISTS "
    "FOR (file:ClinicalAttachment) REQUIRE file.uuid IS UNIQUE",
    "CREATE CONSTRAINT clinical_operation_key_unique IF NOT EXISTS "
    "FOR (operation:ClinicalOperation) REQUIRE (operation.scope, operation.request_key) IS UNIQUE",
    "CREATE CONSTRAINT clinical_event_id_unique IF NOT EXISTS "
    "FOR (operation:ClinicalOperation) REQUIRE operation.event_id IS UNIQUE",
    "CREATE RANGE INDEX clinical_audit_retry IF NOT EXISTS "
    "FOR (operation:ClinicalOperation) ON (operation.next_attempt_at)",
    "CREATE CONSTRAINT reference_code_set_uuid_unique IF NOT EXISTS "
    "FOR (catalog:ReferenceCodeSet) REQUIRE catalog.uuid IS UNIQUE",
    "CREATE CONSTRAINT reference_code_uuid_unique IF NOT EXISTS "
    "FOR (code:ReferenceCode) REQUIRE code.uuid IS UNIQUE",
    "CREATE CONSTRAINT reference_code_set_code_unique IF NOT EXISTS "
    "FOR (code:ReferenceCode) REQUIRE (code.set_uuid, code.code) IS UNIQUE",
    "CREATE CONSTRAINT clinical_entry_public_uuid_unique IF NOT EXISTS "
    "FOR (entry:ClinicalEntry) REQUIRE entry.public_uuid IS UNIQUE",
    "CREATE CONSTRAINT clinical_version_number_unique IF NOT EXISTS "
    "FOR (version:ClinicalEntryVersion) REQUIRE (version.entry_uuid, version.version_number) IS UNIQUE",
    "CREATE RANGE INDEX clinical_entry_tenant_date IF NOT EXISTS "
    "FOR (entry:ClinicalEntry) ON (entry.tenant_id, entry.clinical_date)",
)
