"""Store clinical records and their version history in Neo4j."""

import json
from datetime import date, datetime
from uuid import UUID, uuid4

from neo4j.time import Date, DateTime

from backend.aura_health_hub.errors import ServiceError
from backend.infrastructure.neo4j import graph_session
from .graph_schema import CODED_ENTRY_TYPES, ENCOUNTER_CHILDREN, ENCOUNTER_SECTION_TYPES, ENTRY_TYPES, SCHEMA_STATEMENTS
from .states import CorrectionPlan, EntryState, SignPlan


# Save a copy of the entry content as JSON.
def _snapshot(value):
    return json.dumps(value, ensure_ascii=False, default=_snapshot_date, allow_nan=False)


# Write dates in the same format as the API.
def _snapshot_date(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"Unsupported snapshot data: {type(value).__name__}")


# Convert Neo4j dates and times for the API response.
def _native(value):
    return value.to_native() if isinstance(value, (Date, DateTime)) else value


class ClinicalEntryRepository:
    # Create the clinical indexes and constraints.
    def initialize_schema(self):
        with graph_session() as session:
            for statement in SCHEMA_STATEMENTS:
                session.run(statement).consume()

    # Save the entry and its related records in one transaction.
    def create(self, patient_uuid, source, kind, clinical_date, content, *, tx=None):
        entry = source | {
            "public_uuid": str(uuid4()), "entry_type": kind, "clinical_date": clinical_date,
            "status": "unsigned",
        }
        if tx is not None:
            return self._create(tx, str(patient_uuid), entry, content)
        with graph_session() as session:
            return session.execute_write(self._create, str(patient_uuid), entry, content)

    # Save the patient entry and any encounter details together.
    def _create(self, tx, patient_uuid, entry, content):
        content = self._snapshot_codes(tx, entry["entry_type"], content)
        row = self._write_entry(tx, patient_uuid, entry, content)
        if row is None:
            return None
        self._write_sections(tx, patient_uuid, entry, content)
        if encounter_uuid := content.get("encounter_uuid"):
            self._link_result(tx, patient_uuid, encounter_uuid, entry)
        return self._output(row)

    # Copy the code labels that were visible when this version was saved.
    def _snapshot_codes(self, tx, kind, content):
        captured = dict(content)
        if kind == "encounter":
            for field, (section_type, _) in ENCOUNTER_CHILDREN.items():
                if field in content:
                    captured[field] = [self._snapshot_codes(tx, section_type, item) for item in content[field]]
        if kind in CODED_ENTRY_TYPES and (uuids := content.get("code_uuids")):
            rows = tx.run(
                """
                MATCH (catalog:ReferenceCodeSet)-[:CONTAINS]->(code:ReferenceCode)
                WHERE code.uuid IN $uuids AND code.active
                RETURN code {.uuid, .code, .display_name,
                             set_uuid: catalog.uuid, set_name: catalog.name, set_version: catalog.version} AS item
                """,
                uuids=uuids,
            )
            by_uuid = {row["item"]["uuid"]: row["item"] for row in rows}
            if len(by_uuid) != len(uuids):
                raise ServiceError("VALIDATION_FAILED", "Choose existing active reference codes.", ["code_uuids"])
            captured["code_references"] = [by_uuid[uuid] for uuid in uuids]
        return captured

    # Keep graph links in sync with the current clinical version.
    def _replace_code_links(self, tx, entry_uuid, uuids):
        tx.run(
            """
            MATCH (entry:ClinicalEntry {public_uuid: $entry_uuid})
            OPTIONAL MATCH (entry)-[old:CODED_AS]->(:ReferenceCode)
            DELETE old
            WITH DISTINCT entry
            UNWIND $uuids AS uuid
            MATCH (code:ReferenceCode {uuid: uuid})
            CREATE (entry)-[:CODED_AS]->(code)
            """,
            entry_uuid=entry_uuid, uuids=uuids,
        ).consume()

    # Link the result to an encounter under the same patient and facility.
    def _link_result(self, tx, patient_uuid, encounter_uuid, entry):
        relationship = ENTRY_TYPES[entry["entry_type"]][1]
        row = tx.run(
            f"""
            MATCH (patient:Patient {{public_uuid: $patient_uuid}})-[:HAS_ENCOUNTER]->
                    (encounter:Encounter {{public_uuid: $encounter_uuid}}),
                  (patient)-[:{relationship}]->(result:ClinicalEntry {{public_uuid: $entry_uuid}})
            WHERE encounter.tenant_id = result.tenant_id
            CREATE (encounter)-[:{relationship}]->(result)
            RETURN result.public_uuid AS uuid
            """,
            patient_uuid=patient_uuid, encounter_uuid=encounter_uuid, entry_uuid=entry["public_uuid"],
        ).single()
        if row is None:
            raise ServiceError("VALIDATION_FAILED", "The encounter is not available for this result.", ["encounter_uuid"])

    # Save the related sections under the same patient.
    def _write_sections(self, tx, patient_uuid, entry, content):
        for field, (kind, date_field) in ENCOUNTER_CHILDREN.items():
            for item in content.get(field, ()):
                child = entry | {
                    "public_uuid": str(uuid4()), "entry_type": kind, "encounter_uuid": entry["public_uuid"],
                    "clinical_date": item[date_field] if date_field else entry["clinical_date"],
                }
                self._write_entry(tx, patient_uuid, child, item)

    # Save an entry and its first version using the correct graph labels.
    def _write_entry(self, tx, patient_uuid, entry, content):
        label, relationship = ENTRY_TYPES[entry["entry_type"]]
        fields = {
            key: value for key, value in content.items()
            if key not in ENCOUNTER_CHILDREN and key not in {"code_uuids", "code_references"}
        }
        row = tx.run(
            f"""
            MATCH (patient:Patient {{public_uuid: $patient_uuid}})
            CREATE (patient)-[:{relationship}]->(entry:ClinicalEntry:{label})
            SET entry = $fields, entry += $entry, entry.created_at = datetime()
            CREATE (entry)-[:HAS_VERSION]->(version:ClinicalEntryVersion {{
                entry_uuid: entry.public_uuid, version_number: 1, snapshot_json: $snapshot,
                created_by: entry.clinician_id, created_at: entry.created_at,
                clinical_date: entry.clinical_date, signed_at: entry.signed_at, signed_by: entry.signed_by
            }})
            RETURN properties(entry) AS entry, version.snapshot_json AS content
            """,
            patient_uuid=patient_uuid, entry=entry, fields=fields, snapshot=_snapshot(content),
        ).single()
        if row is not None and (uuids := content.get("code_uuids")):
            self._replace_code_links(tx, entry["public_uuid"], uuids)
        return row

    # Apply the allowed facilities before filtering and sorting the timeline.
    def list(self, patient_uuids, tenant_id, filters):
        query = """
            MATCH (patient:Patient) WHERE patient.public_uuid IN $patient_uuids
            WITH collect(patient) AS patients
            WHERE size(patients) = size($patient_uuids)
            UNWIND patients AS patient
            OPTIONAL MATCH (patient)-->(entry:ClinicalEntry)
            WHERE entry.tenant_id IN $tenant_ids AND entry.superseded_at IS NULL
              AND ($kind IS NULL OR entry.entry_type = $kind)
              AND ($date_from IS NULL OR entry.clinical_date >= $date_from)
              AND ($date_to IS NULL OR entry.clinical_date <= $date_to)
              AND ($facility IS NULL OR entry.tenant_id = $facility)
            OPTIONAL MATCH (entry)-[:HAS_VERSION]->(version:ClinicalEntryVersion)
            WHERE version.version_number = coalesce(entry.active_version, 1)
            RETURN properties(entry) AS entry, version.snapshot_json AS content
            ORDER BY entry.clinical_date DESC, entry.created_at DESC, entry.public_uuid ASC
        """
        tenant_ids = [tenant_id] if isinstance(tenant_id, int) else list(tenant_id)
        params = dict(kind=None, date_from=None, date_to=None, facility=None) | filters
        with graph_session() as session:
            rows = list(session.run(query, patient_uuids=[str(uuid) for uuid in patient_uuids], tenant_ids=tenant_ids, **params))
        return [self._output(row) for row in rows if row["entry"]] if rows else None

    # Find a tenant's entry, its patient, and its latest version.
    def load(self, entry_uuid, tenant_id):
        query = """
            MATCH (patient:Patient)-->(entry:ClinicalEntry {public_uuid: $entry_uuid, tenant_id: $tenant_id})
                  -[:HAS_VERSION]->(version:ClinicalEntryVersion)
            WHERE entry.superseded_at IS NULL AND version.version_number = coalesce(entry.active_version, 1)
            RETURN patient.public_uuid AS patient_uuid, properties(entry) AS entry, version.snapshot_json AS content
        """
        with graph_session() as session:
            row = session.run(query, entry_uuid=str(entry_uuid), tenant_id=tenant_id).single()
        if row is None:
            return None
        return UUID(row["patient_uuid"]), self._output(row)

    # Apply a change while holding the entry's write lock.
    def apply_transition(self, patient_uuid, entry_uuid, tenant_id, clinician_id, make_plan, *, tx=None):
        if tx is not None:
            return self._apply_transition(tx, str(patient_uuid), str(entry_uuid), tenant_id, clinician_id, make_plan)
        with graph_session() as session:
            return session.execute_write(
                self._apply_transition, str(patient_uuid), str(entry_uuid), tenant_id, clinician_id, make_plan,
            )

    # Use the current state so concurrent requests cannot sign or replace the wrong version.
    def _apply_transition(self, tx, patient_uuid, entry_uuid, tenant_id, clinician_id, make_plan):
        # Updating a property from its own value takes a Neo4j write lock before reading state.
        row = tx.run(
            """
            MATCH (:Patient {public_uuid: $patient_uuid})-->(entry:ClinicalEntry {
                public_uuid: $entry_uuid, tenant_id: $tenant_id, clinician_id: $clinician_id
            })
            WHERE entry.superseded_at IS NULL AND NOT entry.entry_type IN $section_types
            SET entry.lifecycle_revision = coalesce(entry.lifecycle_revision, 0) + 1
            WITH entry MATCH (entry)-[:HAS_VERSION]->(version:ClinicalEntryVersion)
            RETURN coalesce(entry.active_version, 1) AS active_version,
                   max(version.version_number) AS latest_version, entry.signed_at IS NOT NULL AS signed,
                   entry.entry_type AS kind
            """,
            patient_uuid=patient_uuid, entry_uuid=entry_uuid, tenant_id=tenant_id, clinician_id=clinician_id,
            section_types=list(ENCOUNTER_SECTION_TYPES),
        ).single()
        if row is None:
            raise ServiceError("CLINICAL_STATE_CONFLICT", "The entry is no longer available for this change.")
        state = EntryState(row["active_version"], row["latest_version"], row["signed"])
        plan = make_plan(state)
        if isinstance(plan, SignPlan):
            return self._sign(tx, patient_uuid, entry_uuid, plan)
        content = self._snapshot_codes(tx, row["kind"], plan.content)
        return self._save_correction(tx, entry_uuid, clinician_id, plan, content)

    # Save a new unsigned correction while leaving the approved version active.
    def _save_correction(self, tx, entry_uuid, clinician_id, plan: CorrectionPlan, content):
        row = tx.run(
            """
            MATCH (entry:ClinicalEntry {public_uuid: $entry_uuid})
            CREATE (entry)-[:HAS_VERSION]->(version:ClinicalEntryVersion {
                entry_uuid: $entry_uuid, version_number: $number, snapshot_json: $snapshot,
                created_by: $clinician_id, created_at: datetime(), clinical_date: $clinical_date,
                correction_reason: $reason
            })
            RETURN properties(version) AS version
            """,
            entry_uuid=entry_uuid, number=plan.version_number, snapshot=_snapshot(content),
            clinician_id=clinician_id, clinical_date=plan.clinical_date, reason=plan.reason,
        ).single(strict=True)
        return self._version_output(row["version"])

    # Sign the chosen version and make it visible in the record.
    def _sign(self, tx, patient_uuid, entry_uuid, plan):
        row = tx.run(
            """
            MATCH (entry:ClinicalEntry {public_uuid: $entry_uuid})-[:HAS_VERSION]->
                (version:ClinicalEntryVersion {version_number: $number})
            WHERE version.signed_at IS NULL
            SET version.signed_at = datetime(), version.signed_by = entry.clinician_id,
                entry.active_version = version.version_number, entry.status = 'signed',
                entry.signed_at = version.signed_at, entry.signed_by = version.signed_by,
                entry.clinical_date = coalesce(version.clinical_date, entry.clinical_date)
            RETURN properties(entry) AS entry, version.snapshot_json AS content
            """,
            entry_uuid=entry_uuid, number=plan.version_number,
        ).single()
        if row is None:
            raise ServiceError("CLINICAL_STATE_CONFLICT", "This version has already been signed.")
        kind = row["entry"]["entry_type"]
        if kind == "encounter":
            self._sign_sections(tx, patient_uuid, row, plan.version_number)
        elif kind in CODED_ENTRY_TYPES and plan.version_number > 1:
            self._replace_code_links(tx, entry_uuid, json.loads(row["content"]).get("code_uuids", []))
        return self._output(row)

    # Sign or replace the encounter sections without deleting old content.
    def _sign_sections(self, tx, patient_uuid, row, version_number):
        parent = row["entry"]
        entry_uuid = parent["public_uuid"]
        if version_number == 1:
            tx.run(
                """
                MATCH (:Patient {public_uuid: $patient_uuid})-->(section:ClinicalEntry {encounter_uuid: $entry_uuid})
                      -[:HAS_VERSION]->(version:ClinicalEntryVersion {version_number: 1})
                WHERE section.entry_type IN $section_types
                SET section.status = 'signed', section.signed_at = $signed_at, section.signed_by = $signed_by,
                    version.signed_at = $signed_at, version.signed_by = $signed_by
                """,
                patient_uuid=patient_uuid, entry_uuid=entry_uuid,
                signed_at=parent["signed_at"], signed_by=parent["signed_by"], section_types=list(ENCOUNTER_SECTION_TYPES),
            ).consume()
            return

        # The parent snapshot keeps earlier sections; only the new sections appear in current views.
        tx.run(
            """
            MATCH (:Patient {public_uuid: $patient_uuid})-->(section:ClinicalEntry {encounter_uuid: $entry_uuid})
            WHERE section.superseded_at IS NULL AND section.entry_type IN $section_types
            SET section.superseded_at = $signed_at
            """,
            patient_uuid=patient_uuid, entry_uuid=entry_uuid, signed_at=parent["signed_at"],
            section_types=list(ENCOUNTER_SECTION_TYPES),
        ).consume()
        source_fields = (
            "public_uuid", "tenant_id", "clinician_id", "facility_name", "clinician_name",
            "clinical_date", "status", "signed_at", "signed_by",
        )
        content = json.loads(row["content"])
        for procedure in content.get("procedures", ()):
            procedure["procedure_date"] = date.fromisoformat(procedure["procedure_date"])
        self._write_sections(tx, patient_uuid, {key: parent.get(key) for key in source_fields}, content)

    # List versions visible to this doctor without showing another doctor's draft.
    def versions(self, patient_uuid, entry_uuid, tenant_id, clinician_id):
        with graph_session() as session:
            rows = session.run(
                """
                MATCH (:Patient {public_uuid: $patient_uuid})-->(entry:ClinicalEntry {
                    public_uuid: $entry_uuid, tenant_id: $tenant_id
                })-[:HAS_VERSION]->(version:ClinicalEntryVersion)
                WHERE entry.superseded_at IS NULL
                  AND (version.signed_at IS NOT NULL OR version.version_number = 1 OR entry.clinician_id = $clinician_id)
                RETURN properties(version) AS version ORDER BY version.version_number
                """,
                patient_uuid=str(patient_uuid), entry_uuid=str(entry_uuid), tenant_id=tenant_id, clinician_id=clinician_id,
            )
            return [self._version_output(row["version"]) for row in rows]

    # Return version details without exposing internal graph fields.
    def _version_output(self, version):
        fields = ("version_number", "created_by", "created_at", "correction_reason", "signed_at", "signed_by")
        return {name: _native(version.get(name)) for name in fields} | {
            "status": "signed" if version.get("signed_at") else "unsigned",
            "snapshot": json.loads(version["snapshot_json"]),
        }

    # Return the fields and saved content used by the API.
    def _output(self, row):
        entry = row["entry"]
        fields = (
            "public_uuid", "entry_type", "tenant_id", "clinician_id", "facility_name", "clinician_name",
            "clinical_date", "created_at", "status", "signed_at", "encounter_uuid",
        )
        return {key: _native(entry.get(key)) for key in fields} | {"content": json.loads(row["content"])}


# Keep the prior repository import for callers of the first clinical slice.
ClinicalRecordRepository = ClinicalEntryRepository
