"""Sprint 1 graph shape and its Community-compatible schema definitions."""

from collections.abc import Iterator
from datetime import date, datetime
from typing import TypedDict
from uuid import UUID


class PatientProperties(TypedDict):
    """Define native Python properties for the committed graph patient."""
    public_uuid: str
    full_name: str
    date_of_birth: date
    gender: str
    phone: str
    created_by_tenant_id: int
    created_by_user_id: int
    created_at: datetime
    projection_revision: int


class PatientIdentifierProperties(TypedDict):
    """Define a typed graph identifier pair."""
    id_type: str
    id_value: str


class PatientSearchCriteria(TypedDict, total=False):
    """Define the supported parameterized national-index filters."""

    public_uuid: UUID | str | None
    full_name: str | None
    date_of_birth: date | None
    phone: str | None
    id_type: str | None
    id_value: str | None


# Each identifier has one incoming HAS_IDENTIFIER link from a Patient.
# The link carries no properties. Presence, types, and cardinality belong to the writer.
PATIENT_LABEL = "Patient"
PATIENT_IDENTIFIER_LABEL = "PatientIdentifier"
IDENTIFIER_RELATIONSHIP = (PATIENT_LABEL, "HAS_IDENTIFIER", PATIENT_IDENTIFIER_LABEL)

NODE_UNIQUENESS = {
    "patient_public_uuid_unique": (PATIENT_LABEL, ("public_uuid",)),
    "patient_identifier_pair_unique": (PATIENT_IDENTIFIER_LABEL, ("id_type", "id_value")),
}
RANGE_INDEXES = {
    "patient_full_name_idx": (PATIENT_LABEL, ("full_name",)),
    "patient_date_of_birth_idx": (PATIENT_LABEL, ("date_of_birth",)),
    "patient_phone_idx": (PATIENT_LABEL, ("phone",)),
}


def schema_statements() -> Iterator[str]:
    """Yield idempotent DDL built only from the fixed definitions above."""
    for name, (label, properties) in NODE_UNIQUENESS.items():
        columns = ", ".join(f"node.{property_name}" for property_name in properties)
        yield (
            f"CREATE CONSTRAINT {name} IF NOT EXISTS FOR (node:{label}) "
            f"REQUIRE ({columns}) IS UNIQUE"
        )
    for name, (label, properties) in RANGE_INDEXES.items():
        columns = ", ".join(f"node.{property_name}" for property_name in properties)
        yield f"CREATE RANGE INDEX {name} IF NOT EXISTS FOR (node:{label}) ON ({columns})"
