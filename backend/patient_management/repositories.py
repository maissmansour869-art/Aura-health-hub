"""Patient Management's IGraph interface and Neo4j persistence."""

import atexit
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from threading import Lock
from typing import Protocol, Unpack, cast, get_type_hints
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from neo4j import Driver, GraphDatabase, ManagedTransaction, Session
from neo4j.exceptions import DriverError, TransientError
from neo4j.time import Date, DateTime

from .graph_schema import (
    NODE_UNIQUENESS,
    RANGE_INDEXES,
    PatientIdentifierProperties,
    PatientProperties,
    PatientSearchCriteria,
    schema_statements,
)


GRAPH_UNAVAILABLE_ERRORS = (DriverError, TransientError)

_graph_pool_lock = Lock()
_graph_pool = None


class IGraph(Protocol):
    """Define the graph-only persistence boundary consumed by Patient Management."""
    def search_patients(self, **criteria: Unpack[PatientSearchCriteria]) -> list[PatientProperties]:
        """Read graph patients that satisfy every supplied filter."""
        ...

    def get_patient(self, public_uuid: UUID | str) -> PatientProperties | None:
        """Resolve the patient record by its public UUID."""
        ...

    def apply_projection(
        self, patient: PatientProperties, identifiers: Iterable[PatientIdentifierProperties],
    ) -> int:
        """Atomically apply the snapshot unless an equal or newer revision already exists."""
        ...

    def list_identifiers(self, public_uuid: UUID | str) -> list[PatientIdentifierProperties]:
        """Read all identifier pairs attached to a graph patient."""
        ...


_PATIENT_TYPES = get_type_hints(PatientProperties)
_IDENTIFIER_TYPES = get_type_hints(PatientIdentifierProperties)
_PATIENT_FIELDS = ", ".join(f".{name}" for name in _PATIENT_TYPES)


class PatientGraphRepository(IGraph):
    """Implement versioned patient graph reads and writes in Neo4j."""
    def search_patients(self, **criteria: Unpack[PatientSearchCriteria]) -> list[PatientProperties]:
        """Read graph patients that satisfy every supplied filter."""
        if criteria.keys() - PatientSearchCriteria.__annotations__.keys():
            raise ValueError("Patient search contains an unsupported criterion.")
        parameters = {name: value for name, value in criteria.items() if value is not None}
        if not parameters:
            raise ValueError("Patient search requires at least one criterion.")
        has_identifier = "id_type" in parameters and "id_value" in parameters
        if not has_identifier and ("id_type" in parameters or "id_value" in parameters):
            raise ValueError("Identifier search requires both type and value.")
        if "public_uuid" in parameters:
            parameters["public_uuid"] = str(parameters["public_uuid"])

        match = (
            "MATCH (:PatientIdentifier {id_type: $id_type, id_value: $id_value})<-[:HAS_IDENTIFIER]-(p:Patient)"
            if has_identifier else "MATCH (p:Patient)"
        )
        predicates = [f"p.{name} = ${name}" for name in parameters if name not in _IDENTIFIER_TYPES]
        where = " WHERE " + " AND ".join(predicates) if predicates else ""
        with _graph_session() as session:
            records = session.run(
                f"{match}{where} RETURN DISTINCT p{{{_PATIENT_FIELDS}}} AS patient ORDER BY patient.public_uuid",
                parameters,
            )
            return [_native_patient(record["patient"]) for record in records]

    def get_patient(self, public_uuid: UUID | str) -> PatientProperties | None:
        """Resolve the patient record by its public UUID."""
        return next(iter(self.search_patients(public_uuid=public_uuid)), None)

    def apply_projection(
        self, patient: PatientProperties, identifiers: Iterable[PatientIdentifierProperties],
    ) -> int:
        """Atomically apply the snapshot unless an equal or newer revision already exists."""
        _validate_properties(patient, _PATIENT_TYPES, "Patient")
        if str(UUID(patient["public_uuid"])) != patient["public_uuid"]:
            raise ValueError("Patient public_uuid must use canonical UUID spelling.")
        if patient["projection_revision"] < 1:
            raise ValueError("Patient projection revision must be positive.")
        if patient["created_at"].utcoffset() is None:
            raise ValueError("Patient created_at must include a time zone.")

        pairs = list(identifiers)
        for identifier in pairs:
            _validate_properties(identifier, _IDENTIFIER_TYPES, "Patient identifier")
        if len({(identifier["id_type"], identifier["id_value"]) for identifier in pairs}) != len(pairs):
            raise ValueError("A patient projection cannot contain duplicate identifier pairs.")
        pairs.sort(key=lambda row: (row["id_type"], row["id_value"]))
        with _graph_session() as session:
            return session.execute_write(_apply_projection, patient, pairs)

    def list_identifiers(self, public_uuid: UUID | str) -> list[PatientIdentifierProperties]:
        """Read all identifier pairs attached to a graph patient."""
        with _graph_session() as session:
            records = session.run(
                "MATCH (:Patient {public_uuid: $uuid})-[:HAS_IDENTIFIER]->(i:PatientIdentifier) "
                "RETURN i.id_type AS id_type, i.id_value AS id_value ORDER BY id_type, id_value",
                uuid=str(public_uuid),
            )
            return [{"id_type": row["id_type"], "id_value": row["id_value"]} for row in records]


def _native_patient(properties: Mapping[str, object]) -> PatientProperties:
    """Convert Neo4j date and time values to native Python values."""
    return cast(PatientProperties, {
        field: value.to_native() if isinstance(value, (Date, DateTime)) else value
        for field, value in properties.items()
    })


def _validate_properties(values: Mapping[str, object], expected: Mapping[str, type], label: str) -> None:
    """Reject incomplete projections or properties with an incorrect native type."""
    if not isinstance(values, Mapping) or values.keys() != expected.keys():
        raise ValueError(f"{label} must contain exactly the approved properties.")
    if any(type(values[name]) is not value_type for name, value_type in expected.items()):
        raise ValueError(f"{label} contains a property with an invalid type.")


def _apply_projection(
    graph: ManagedTransaction, patient: PatientProperties, identifiers: list[PatientIdentifierProperties],
) -> int:
    """Read and advance the graph revision under a lock in the managed transaction."""
    public_uuid = patient["public_uuid"]
    revision = patient["projection_revision"]
    # Neo4j holds this patient node lock until commit, so concurrent revisions cannot overwrite a newer one.
    current = graph.run(
        "MERGE (p:Patient {public_uuid: $uuid}) ON CREATE SET p.projection_revision = 0 "
        "SET p._aura_projection_lock = true REMOVE p._aura_projection_lock "
        "RETURN p.projection_revision AS revision",
        uuid=public_uuid,
    ).single(strict=True)["revision"]
    if type(current) is not int or current < 0:
        raise ValueError("Stored patient projection revision is invalid.")
    if current >= revision:
        return current

    existing = graph.run(
        "MATCH (:Patient {public_uuid: $uuid})-[:HAS_IDENTIFIER]->(i) "
        "RETURN i:PatientIdentifier AS identifier, i.id_type AS kind, i.id_value AS value",
        uuid=public_uuid,
    ).data()
    if any(not row["identifier"] or not isinstance(row["kind"], str) or not isinstance(row["value"], str) for row in existing):
        raise ValueError("Patient has an invalid stored identifier relationship.")
    existing_pairs = {(row["kind"], row["value"]) for row in existing}
    incoming_pairs = {(row["id_type"], row["id_value"]) for row in identifiers}
    if len(existing_pairs) != len(existing):
        raise ValueError("Patient has duplicate stored identifier relationships.")
    if not existing_pairs <= incoming_pairs:
        raise ValueError("A new projection cannot omit previously registered identifiers.")
    for identifier in identifiers:
        _ensure_identifier_owner(graph, public_uuid, identifier)
    graph.run("MATCH (p:Patient {public_uuid: $uuid}) SET p += $patient", uuid=public_uuid, patient=patient).consume()
    return revision


def _ensure_identifier_owner(
    graph: ManagedTransaction, public_uuid: str, identifier: PatientIdentifierProperties,
) -> None:
    """Enforce single patient ownership of each identifier while the node is locked."""
    parameters = {"uuid": public_uuid, "kind": identifier["id_type"], "value": identifier["id_value"]}
    # Take a node write lock before checking owners, including when a concurrent writer created the node.
    record = graph.run(
        "MATCH (p:Patient {public_uuid: $uuid}) "
        "MERGE (i:PatientIdentifier {id_type: $kind, id_value: $value}) "
        "SET i._aura_projection_lock = true REMOVE i._aura_projection_lock "
        "WITH p, i OPTIONAL MATCH (owner)-[link:HAS_IDENTIFIER]->(i) "
        "RETURN count(link) AS total, count(CASE WHEN owner = p THEN link END) AS local",
        parameters,
    ).single(strict=True)
    if record["total"] > 1 or record["total"] != record["local"]:
        raise ValueError("Patient identifier already has a different or invalid owner.")
    if not record["total"]:
        graph.run(
            "MATCH (p:Patient {public_uuid: $uuid}), (i:PatientIdentifier {id_type: $kind, id_value: $value}) "
            "CREATE (p)-[:HAS_IDENTIFIER]->(i)",
            parameters,
        ).consume()


@contextmanager
def _graph_session() -> Iterator[Session]:
    """Open a per-operation session over the configured Neo4j connection pool."""
    database = settings.NEO4J_DATABASE.strip()
    if not database or database.casefold() == "system":
        raise ImproperlyConfigured("NEO4J_DATABASE must name a user database.")
    with _pooled_graph_driver().session(database=database) as session:
        yield session


def _pooled_graph_driver() -> Driver:
    """Reuse Neo4j's thread-safe driver across graph sessions in this process."""
    global _graph_pool
    config = (settings.NEO4J_URI, settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD, settings.NEO4J_REQUIRE_TLS)
    with _graph_pool_lock:
        if _graph_pool is None or _graph_pool[0] != config:
            driver = open_graph_driver()
            if _graph_pool is not None:
                _graph_pool[1].close()
            _graph_pool = (config, driver)
        return _graph_pool[1]


def open_graph_driver() -> Driver:
    """Create a Neo4j driver. The caller is responsible for closing it."""
    if not all((settings.NEO4J_URI, settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD)):
        raise ImproperlyConfigured(
            "Neo4j requires NEO4J_URI, NEO4J_USERNAME, and NEO4J_PASSWORD."
        )
    if settings.NEO4J_REQUIRE_TLS and urlsplit(settings.NEO4J_URI).scheme not in {"neo4j+s", "bolt+s"}:
        raise ImproperlyConfigured("Neo4j requires a certificate-verified TLS connection.")

    return GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD),
        connection_timeout=5,
    )


@atexit.register
def close_graph_pool() -> None:
    """Release pooled graph connections when the process or test environment stops."""
    global _graph_pool
    with _graph_pool_lock:
        if _graph_pool is not None:
            _graph_pool[1].close()
            _graph_pool = None


def initialize_patient_graph_schema() -> None:
    """Apply and verify the Patient Management schema through its graph repository."""
    fields = ("type", "entityType", "labelsOrTypes", "properties")
    constraints = {
        name: ("UNIQUENESS", "NODE", [label], list(properties))
        for name, (label, properties) in NODE_UNIQUENESS.items()
    }
    indexes = {
        name: ("RANGE", "NODE", [label], list(properties), name if name in constraints else None)
        for name, (label, properties) in (NODE_UNIQUENESS | RANGE_INDEXES).items()
    }
    with _graph_session() as session:
        for statement in schema_statements():
            session.run(statement).consume()
        _verify_schema_definitions(session, "SHOW CONSTRAINTS", fields, constraints)
        _verify_schema_definitions(session, "SHOW INDEXES", (*fields, "owningConstraint"), indexes)
        for name in indexes:
            session.run("CALL db.awaitIndex($name, 60)", name=name).consume()


def _verify_schema_definitions(
    session: Session,
    command: str,
    fields: tuple[str, ...],
    expected: dict[str, tuple[object, ...]],
) -> None:
    """Compare live indexes or constraints to the required definitions."""
    columns = ", ".join(("name", *fields))
    result = session.run(
        f"{command} YIELD {columns} WHERE name IN $names RETURN {columns}",
        names=list(expected),
    )
    # Cypher 5 and 25 report different names for the same node uniqueness constraint.
    found = {
        row["name"]: tuple(
            "UNIQUENESS" if field == "type" and row[field] == "NODE_PROPERTY_UNIQUENESS" else row[field]
            for field in fields
        )
        for row in result
    }
    mismatched = [name for name, definition in expected.items() if found.get(name) != definition]
    if mismatched:
        raise ImproperlyConfigured("Unexpected Neo4j schema for: " + ", ".join(mismatched))
