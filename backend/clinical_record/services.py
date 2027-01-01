"""Authorize clinical operations and coordinate the stores and audit log."""

from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from backend.access_control.permissions import Permission
from backend.access_control.services import AccessService
from backend.audit.services import AuditService
from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.services import PatientRegistryReader
from backend.identity_tenant.merge_registry import PatientMergeRegistry
from backend.infrastructure.neo4j import GRAPH_UNAVAILABLE_ERRORS
from .attachments import ClinicalAttachmentRepository, read_upload
from .storage import ObjectStorageService
from .upload_recovery import AttachmentRecoveryService
from .graph_schema import ENCOUNTER_SECTION_TYPES, RESULT_TYPES
from .operations import ClinicalOperations
from .repositories import ClinicalEntryRepository
from .serializers import CorrectionInput, SignInput
from .states import signing_state_for, state_for
from .strategies import VALIDATORS


class ClinicalEntryService:
    # Use the selected database for access checks, identity, and audit.
    def __init__(self, *, using):
        self.access = AccessService(using=using)
        self.registry = PatientRegistryReader(using=using)
        self.merges = PatientMergeRegistry(using=using)
        self.audit = AuditService(using=using)
        self.records = ClinicalEntryRepository()
        self.operations = ClinicalOperations(using=using)
        self.recovery = AttachmentRecoveryService(using=using)

    # Check the doctor's access to the patient.
    def _scope(self, actor, patient_uuid, permission):
        self.access.require_permission(actor, permission)
        tenant_id = self.access.facility(actor)
        self._require_patient(patient_uuid, tenant_id)
        return tenant_id

    # Check that the identity belongs to the facility and is ready to use.
    def _require_patient(self, patient_uuid, tenant_id, *, missing_message="Patient not found."):
        patient = self.registry.get_patient(patient_uuid)
        if patient is None or patient.created_by_tenant_id != tenant_id:
            raise ServiceError("NOT_FOUND", missing_message)
        if not patient.projection_confirmed:
            raise ServiceError("SERVICE_UNAVAILABLE", "Patient synchronization is pending.")

    # Check the entry and record which doctor and facility created it.
    def create(self, actor, patient_uuid, kind, payload, ip, *, key, file=None):
        tenant_id = self._scope(actor, patient_uuid, Permission.WRITE_CLINICAL_RECORD)
        metadata = read_upload(file) if file is not None else None
        content, clinical_date = self.validate_entry(kind, payload, has_attachment=metadata is not None)
        attachment = None
        if metadata:
            attachment_id = str(uuid5(NAMESPACE_URL, f"aura:{actor.user.public_uuid}:{patient_uuid}:{key}:{metadata['sha256']}"))
            attachment = metadata | {"uuid": attachment_id, "object_key": f"clinical/{attachment_id}"}
            content["attachment_uuid"] = attachment_id
        user = actor.user
        source = {
            "tenant_id": tenant_id, "clinician_id": user.pk,
            "facility_name": user.tenant.name, "clinician_name": user.full_name,
        }
        # Save the entry and point the receipt to its first version.
        def write(tx):
            entry = self.records.create(patient_uuid, source, kind, clinical_date, content, tx=tx)
            if entry is None:
                raise ServiceError("SERVICE_UNAVAILABLE", "Patient projection is unavailable.")
            if attachment:
                self.store_attachment(tx, entry["public_uuid"], file, attachment, actor, key)
            return entry, entry["public_uuid"], 1, "content"

        guard = self.merges.guard_write(patient_uuid, tenant_id)
        if attachment:
            guard = self.recovery.upload_guard(guard, attachment["object_key"])
        return self.operations.run(
            actor, key=key, action="CREATE_CLINICAL_ENTRY", entity="ClinicalEntry", target=f"{patient_uuid}:{kind}",
            payload=payload if metadata is None else {"data": payload, "file": metadata}, ip=ip, write=write,
            guard=guard,
        )

    # Link the file metadata before sending bytes to private storage.
    def store_attachment(self, tx, entry_uuid, file, metadata, actor, key):
        ClinicalAttachmentRepository().save(tx, entry_uuid, metadata)
        self.recovery.prepare(metadata, actor, key)
        ObjectStorageService().put(metadata["object_key"], file, metadata["file_size"], metadata["mime_type"])
        self.recovery.commit(tx, metadata["object_key"])

    # Check the result owner before returning any file content.
    def retrieve_attachment(self, actor, attachment_uuid, ip):
        self.access.require_permission(actor, Permission.READ_CLINICAL_RECORD)
        facility = self.access.facility(actor)
        try:
            row = ClinicalAttachmentRepository().find(attachment_uuid, facility)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Clinical storage is unavailable.") from exc
        if row is None:
            raise ServiceError("NOT_FOUND", "Attachment not found.")
        self._require_patient(UUID(row["patient_uuid"]), facility, missing_message="Attachment not found.")
        metadata = row["attachment"]
        content = ObjectStorageService().get(metadata["object_key"], metadata["file_size"])
        if sha256(content).hexdigest() != metadata["sha256"]:
            raise ServiceError("SERVICE_UNAVAILABLE", "Attachment content does not match the record.")
        self.audit.record("VIEW_CLINICAL_ATTACHMENT", "ClinicalAttachment", attachment_uuid, ip, user=actor.user)
        return metadata, content

    # Apply the validation rules for this entry type.
    def validate_entry(self, kind, payload, *, has_attachment=False):
        validator = VALIDATORS[kind]
        if kind in RESULT_TYPES:
            return validator.validate(payload, has_attachment=has_attachment)
        return validator.validate(payload)

    # Keep the live read scope limited to the doctor's own facility.
    def _read_facilities(self, actor, patient_uuid, tenant_id):
        return (tenant_id,)

    # Load only the granted entries after checking the doctor and patient.
    def _read(self, actor, patient_uuid, filters, action, ip):
        tenant_id = self._scope(actor, patient_uuid, Permission.READ_CLINICAL_RECORD)
        try:
            ids = self.merges.clinical_ids(patient_uuid, tenant_id)
            facilities = self._read_facilities(actor, patient_uuid, tenant_id)
            entries = self.records.list(ids, facilities, filters)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Clinical record is unavailable.") from exc
        if entries is None:
            raise ServiceError("SERVICE_UNAVAILABLE", "Patient projection is unavailable.")
        self.audit.record(action, "Patient", patient_uuid, ip, user=actor.user)
        return entries

    # Find the entry only after checking the doctor's role and facility.
    def _entry_access(self, actor, entry_uuid, permission):
        self.access.require_permission(actor, permission)
        tenant_id = self.access.facility(actor)
        try:
            result = self.records.load(entry_uuid, tenant_id)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Clinical record is unavailable.") from exc
        missing_message = "Clinical entry not found."
        if result is None:
            raise ServiceError("NOT_FOUND", missing_message)
        patient_uuid, entry = result
        self._require_patient(patient_uuid, tenant_id, missing_message=missing_message)
        return tenant_id, patient_uuid, entry

    # Return the approved content or the original unsigned entry.
    def detail(self, actor, entry_uuid, ip):
        _, _, entry = self._entry_access(actor, entry_uuid, Permission.READ_CLINICAL_RECORD)
        self.audit.record("VIEW_CLINICAL_ENTRY", "ClinicalEntry", entry_uuid, ip, user=actor.user)
        return entry

    # Return the saved versions visible to this doctor.
    def versions(self, actor, entry_uuid, ip):
        tenant_id, patient_uuid, _ = self._entry_access(actor, entry_uuid, Permission.READ_CLINICAL_RECORD)
        try:
            versions = self.records.versions(patient_uuid, entry_uuid, tenant_id, actor.user.pk)
        except GRAPH_UNAVAILABLE_ERRORS as exc:
            raise ServiceError("SERVICE_UNAVAILABLE", "Clinical record is unavailable.") from exc
        self.audit.record("VIEW_CLINICAL_VERSIONS", "ClinicalEntry", entry_uuid, ip, user=actor.user)
        return versions

    # Restrict signing and correction to the doctor who created the entry.
    def _author_entry(self, actor, entry_uuid):
        tenant_id, patient_uuid, entry = self._entry_access(actor, entry_uuid, Permission.WRITE_CLINICAL_RECORD)
        if entry["clinician_id"] != actor.user.pk:
            raise ServiceError("FORBIDDEN_ROLE", "Only the author can change this entry.")
        if entry["entry_type"] in ENCOUNTER_SECTION_TYPES:
            raise ServiceError("CLINICAL_STATE_CONFLICT", "Sign or correct this section through its encounter.")
        return tenant_id, patient_uuid, entry

    # Sign the exact version selected by the author.
    def sign(self, actor, entry_uuid, payload, ip, *, key):
        tenant_id, patient_uuid, _ = self._author_entry(actor, entry_uuid)
        serializer = SignInput(data=payload)
        serializer.is_valid(raise_exception=True)
        number = serializer.validated_data["version_number"]

        # Check the state again after the repository locks the entry.
        def plan(entry):
            return signing_state_for(entry).sign(entry, number)

        return self._change(actor, patient_uuid, entry_uuid, tenant_id, plan, "SIGN_CLINICAL_ENTRY", ip,
                            key=key, payload=payload, version=number)

    # Save valid corrected content as a new unsigned version.
    def correct(self, actor, entry_uuid, payload, ip, *, key):
        tenant_id, patient_uuid, current = self._author_entry(actor, entry_uuid)
        serializer = CorrectionInput(data=payload)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        kind = current["entry_type"]
        attachment_uuid = current["content"].get("attachment_uuid")
        content, clinical_date = self.validate_entry(kind, data["content"], has_attachment=bool(attachment_uuid))
        if attachment_uuid:
            content["attachment_uuid"] = attachment_uuid
        if kind in RESULT_TYPES:
            encounter_uuid = current["encounter_uuid"]
            if content.get("encounter_uuid", encounter_uuid) != encounter_uuid:
                raise ServiceError("VALIDATION_FAILED", "A correction cannot move a result.", ["encounter_uuid"])
            if encounter_uuid is not None:
                content["encounter_uuid"] = encounter_uuid

        # Use the signed base version to reject an old or duplicate correction.
        def plan(entry):
            return state_for(entry).correct(
                entry, data["base_version_number"], content, clinical_date, data["correction_reason"],
            )

        return self._change(actor, patient_uuid, entry_uuid, tenant_id, plan, "CORRECT_CLINICAL_ENTRY", ip,
                            key=key, payload=payload)

    # Apply a valid change and record the action with its author.
    def _change(self, actor, patient_uuid, entry_uuid, tenant_id, plan, action, ip, *, key, payload, version=None):
        # Keep the receipt tied to the version written by this request.
        def write(tx):
            item = self.records.apply_transition(patient_uuid, entry_uuid, tenant_id, actor.user.pk, plan, tx=tx)
            if version is None:
                return item, entry_uuid, item["version_number"], "snapshot"
            return item, entry_uuid, version, "content"

        return self.operations.run(
            actor, key=key, action=action, entity="ClinicalEntry", target=entry_uuid, payload=payload, ip=ip, write=write,
            guard=self.merges.guard_write(patient_uuid, tenant_id, allow_source=True),
        )

    # Build the summary with allergies and chronic conditions first.
    def summary(self, actor, patient_uuid, ip):
        entries = self._read(actor, patient_uuid, {}, "VIEW_MEDICAL_SUMMARY", ip)
        groups = {
            "allergy": "allergies", "chronic_condition": "chronic_conditions",
            "diagnosis": "recent_diagnoses", "medical_history": "history",
            "vital_sign": "vitals", "medical_procedure": "procedures", "encounter": "care_plans",
        }
        summary = {group: [] for group in groups.values()}
        for entry in entries:
            if group := groups.get(entry["entry_type"]):
                summary[group].append(entry)
        return {"patient_uuid": patient_uuid, **summary}

    # Return the filtered timeline in date order.
    def timeline(self, actor, patient_uuid, filters, ip):
        entries = self._read(actor, patient_uuid, filters, "VIEW_MEDICAL_TIMELINE", ip)
        return {"patient_uuid": patient_uuid, "entries": entries}


# Keep one implementation for the clinical service roles in the diagrams.
ClinicalRecordService = ClinicalEntryService
ClinicalService = ClinicalEntryService
