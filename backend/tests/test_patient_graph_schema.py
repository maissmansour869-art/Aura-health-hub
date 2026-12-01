"""DB-06 Neo4j Community schema and patient search coverage."""

from datetime import date, datetime, timezone
from io import StringIO
from typing import get_type_hints
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from neo4j.exceptions import ConstraintError

from backend.identity_tenant.models import PatientIdentifier
from backend.patient_management import graph_schema as schema


CONSTRAINTS = {
    "patient_public_uuid_unique": ("Patient", ["public_uuid"]),
    "patient_identifier_pair_unique": ("PatientIdentifier", ["id_type", "id_value"]),
}
INDEXES = {
    "patient_full_name_idx": ("Patient", ["full_name"]),
    "patient_date_of_birth_idx": ("Patient", ["date_of_birth"]),
    "patient_phone_idx": ("Patient", ["phone"]),
}


@pytest.fixture
def patient_properties():
    """Supply a complete synthetic Neo4j patient record."""
    return {
        "public_uuid": str(uuid4()),
        "full_name": "Synthetic Sample",
        "date_of_birth": date(2000, 2, 4),
        "gender": "sample",
        "phone": "555-0139",
        "created_by_tenant_id": 11,
        "created_by_user_id": 17,
        "created_at": datetime(2026, 11, 29, tzinfo=timezone.utc),
        "projection_revision": 1,
    }


@pytest.mark.parametrize("database", ["", "system"])
def test_schema_command_requires_an_explicit_user_database(settings, monkeypatch, database):
    """Verify that schema command requires an explicit user database."""
    settings.NEO4J_DATABASE = database
    open_driver = Mock()
    monkeypatch.setattr("backend.patient_management.repositories.open_graph_driver", open_driver)
    with pytest.raises(CommandError, match="NEO4J_DATABASE must name a user database"):
        call_command("init_patient_graph_schema")
    open_driver.assert_not_called()


@pytest.mark.live_databases
def test_schema_definitions_are_online_on_community_edition(graph_schema, neo4j_transaction, patient_properties):
    """Verify that schema definitions are online on community edition."""
    editions = graph_schema.run("CALL dbms.components() YIELD edition RETURN DISTINCT edition").value()
    assert "community" in editions and "enterprise" not in editions

    constraints = {
        row["name"]: (row["type"], row["entityType"], row["labelsOrTypes"], row["properties"])
        for row in graph_schema.run("SHOW CONSTRAINTS")
    }
    for name, (label, properties) in CONSTRAINTS.items():
        assert constraints[name] == ("UNIQUENESS", "NODE", [label], properties)

    indexes = {row["name"]: row for row in graph_schema.run("SHOW INDEXES")}
    for name, (label, properties) in (CONSTRAINTS | INDEXES).items():
        row = indexes[name]
        assert (row["type"], row["state"], row["labelsOrTypes"], row["properties"]) == (
            "RANGE", "ONLINE", [label], properties
        )
        assert row["owningConstraint"] == (name if name in CONSTRAINTS else None)

    same_name = patient_properties | {"public_uuid": str(uuid4())}
    with neo4j_transaction() as graph:
        graph.run(
            "UNWIND $examples AS properties CREATE (p:Patient) SET p = properties",
            examples=[patient_properties, same_name],
        ).consume()
        matches = graph.run(
            "MATCH (p:Patient {full_name: $name}) RETURN p.public_uuid AS uuid",
            name=patient_properties["full_name"],
        ).value()
        assert set(matches) == {patient_properties["public_uuid"], same_name["public_uuid"]}


@pytest.mark.live_databases
def test_reapplying_schema_preserves_nodes_and_definitions(graph_schema, patient_properties):
    """Verify that reapplying schema preserves nodes and definitions."""
    old_constraints = graph_schema.run("SHOW CONSTRAINTS YIELD name, id RETURN name, id ORDER BY name").data()
    old_indexes = graph_schema.run("SHOW INDEXES YIELD name, id RETURN name, id ORDER BY name").data()
    graph_schema.run("CREATE (p:Patient $properties)", properties=patient_properties).consume()
    parameters = {"uuid": patient_properties["public_uuid"]}
    try:
        call_command("init_patient_graph_schema", stdout=StringIO())
        assert graph_schema.run("SHOW CONSTRAINTS YIELD name, id RETURN name, id ORDER BY name").data() == old_constraints
        assert graph_schema.run("SHOW INDEXES YIELD name, id RETURN name, id ORDER BY name").data() == old_indexes
        record = graph_schema.run("MATCH (p:Patient {public_uuid: $uuid}) RETURN p.full_name AS name", parameters).single(strict=True)
        assert record["name"] == patient_properties["full_name"]
    finally:
        graph_schema.run("MATCH (p:Patient {public_uuid: $uuid}) DELETE p", parameters).consume()


@pytest.mark.live_databases
def test_schema_rejects_unique_constraint_in_place_of_name_index(neo4j_session):
    """Verify that schema rejects unique constraint in place of name index."""
    neo4j_session.run("DROP INDEX patient_full_name_idx IF EXISTS").consume()
    neo4j_session.run(
        "CREATE CONSTRAINT patient_full_name_idx FOR (p:Patient) REQUIRE p.full_name IS UNIQUE"
    ).consume()
    try:
        with pytest.raises(CommandError, match="Unexpected Neo4j schema for: patient_full_name_idx"):
            call_command("init_patient_graph_schema", stdout=StringIO())
        record = neo4j_session.run(
            "SHOW INDEXES YIELD name, owningConstraint WHERE name = 'patient_full_name_idx' "
            "RETURN owningConstraint"
        ).single(strict=True)
        assert record["owningConstraint"] == "patient_full_name_idx"
    finally:
        neo4j_session.run("DROP CONSTRAINT patient_full_name_idx").consume()
        call_command("init_patient_graph_schema", stdout=StringIO())


@pytest.mark.live_databases
@pytest.mark.parametrize(
    "statement, properties",
    [
        ("CREATE (p:Patient $properties)", {"public_uuid": "00000000-0000-4000-8000-000000000001"}),
        ("CREATE (i:PatientIdentifier $properties)", {"id_type": "NationalID", "id_value": "test-44"}),
    ],
)
def test_graph_rejects_duplicate_keys(graph_schema, neo4j_transaction, statement, properties):
    """Verify that graph rejects duplicate keys."""
    with neo4j_transaction() as graph:
        graph.run(statement, properties=properties).consume()
        with pytest.raises(ConstraintError):
            graph.run(statement, properties=properties).consume()


@pytest.mark.live_databases
def test_graph_can_lookup_every_search_key_with_the_postgresql_uuid(
    graph_schema, neo4j_transaction, migrated_sql, registry_patient_factory
):
    """Verify that graph can lookup every search key with the PostgreSQL UUID."""
    alias = migrated_sql.alias
    patient = registry_patient_factory()
    identifier_rows = PatientIdentifier.objects.using(alias)
    identifier_rows.bulk_create([
        PatientIdentifier(patient=patient, id_type="NationalID", id_value="search-probe-42"),
        PatientIdentifier(patient=patient, id_type="Passport", id_value="search-probe-42"),
    ])
    patient.refresh_from_db()
    public_uuid = str(patient.public_uuid)
    patient_properties: schema.PatientProperties = {
        "public_uuid": public_uuid,
        "full_name": patient.full_name,
        "date_of_birth": patient.date_of_birth,
        "gender": patient.gender,
        "phone": patient.phone,
        "created_by_tenant_id": patient.created_by_tenant_id,
        "created_by_user_id": patient.created_by_user_id,
        "created_at": patient.created_at,
        "projection_revision": patient.graph_revision,
    }
    assert schema.IDENTIFIER_RELATIONSHIP == ("Patient", "HAS_IDENTIFIER", "PatientIdentifier")
    assert get_type_hints(schema.PatientProperties) == {
        name: type(value) for name, value in patient_properties.items()
    }
    assert get_type_hints(schema.PatientIdentifierProperties) == {"id_type": str, "id_value": str}
    identifiers = list(patient.identifiers.values_list("id_type", "id_value"))

    def insert_graph_fixture(graph):
        """Insert matching fixture data into the graph transaction."""
        graph.run(
            "CREATE (p:Patient $properties) WITH p UNWIND $pairs AS pair "
            "CREATE (p)-[:HAS_IDENTIFIER]->(:PatientIdentifier {id_type: pair[0], id_value: pair[1]})",
            properties=patient_properties, pairs=identifiers,
        ).consume()

    def read_projection():
        """Read a consistent revision and identifier set while holding the patient row lock."""
        return graph_schema.run(
            "MATCH (p:Patient {public_uuid: $uuid})-[:HAS_IDENTIFIER]->(i:PatientIdentifier) "
            "RETURN properties(p) AS patient, collect([i.id_type, i.id_value]) AS identifiers",
            uuid=public_uuid,
        ).single()

    # A failed graph write leaves the committed registry and its pending revision intact.
    with neo4j_transaction() as graph:
        insert_graph_fixture(graph)
    assert read_projection() is None
    patient.refresh_from_db()
    assert (patient.graph_revision, patient.graph_synced_revision) == (1, 0)
    assert set(patient.identifiers.values_list("id_type", "id_value")) == set(identifiers)

    try:
        with graph_schema.begin_transaction() as graph:
            insert_graph_fixture(graph)
        patient.refresh_from_db()
        assert patient.graph_synced_revision == 0
        projection = read_projection()
        actual_properties = projection["patient"]
        for field in ("date_of_birth", "created_at"):
            actual_properties[field] = actual_properties[field].to_native()
        assert actual_properties == patient_properties
        assert sorted(tuple(pair) for pair in projection["identifiers"]) == sorted(identifiers)

        for field in ("public_uuid", "full_name", "date_of_birth", "phone"):
            row = graph_schema.run(
                f"MATCH (p:Patient {{{field}: $value}}) RETURN p.public_uuid AS uuid",
                value=patient_properties[field],
            ).single(strict=True)
            assert row["uuid"] == public_uuid

        for kind, value in identifiers:
            row = graph_schema.run(
                "MATCH (p:Patient)-[:HAS_IDENTIFIER]->(:PatientIdentifier {id_type: $kind, id_value: $value}) "
                "RETURN p.public_uuid AS uuid",
                kind=kind, value=value,
            ).single(strict=True)
            assert row["uuid"] == public_uuid

        patient.graph_synced_revision = 1
        patient.save(update_fields=["graph_synced_revision"])
        with transaction.atomic(using=alias):
            additional = identifier_rows.create(patient=patient, id_type="Passport", id_value="search-probe-43")
            patient.graph_revision = 2
            patient.save(update_fields=["graph_revision"])
        unchanged_projection = read_projection()
        assert unchanged_projection["patient"]["projection_revision"] == 1
        assert sorted(tuple(pair) for pair in unchanged_projection["identifiers"]) == sorted(identifiers)

        graph_schema.run(
            "MATCH (p:Patient {public_uuid: $uuid}) SET p.projection_revision = $revision "
            "CREATE (p)-[:HAS_IDENTIFIER]->(:PatientIdentifier {id_type: $kind, id_value: $value})",
            uuid=public_uuid, revision=patient.graph_revision, kind=additional.id_type, value=additional.id_value,
        ).consume()
        patient.refresh_from_db()
        assert (patient.graph_revision, patient.graph_synced_revision) == (2, 1)
        projection = read_projection()
        assert projection["patient"]["public_uuid"] == str(patient.public_uuid)
        assert projection["patient"]["projection_revision"] == patient.graph_revision
        assert sorted(tuple(pair) for pair in projection["identifiers"]) == sorted(
            patient.identifiers.values_list("id_type", "id_value")
        )
        patient.graph_synced_revision = 2
        patient.save(update_fields=["graph_synced_revision"])
        patient.refresh_from_db()
        assert patient.graph_synced_revision == read_projection()["patient"]["projection_revision"]
    finally:
        graph_schema.run(
            "MATCH (p:Patient {public_uuid: $uuid}) OPTIONAL MATCH (p)-[:HAS_IDENTIFIER]->(i:PatientIdentifier) "
            "DETACH DELETE p, i",
            uuid=public_uuid,
        ).consume()
