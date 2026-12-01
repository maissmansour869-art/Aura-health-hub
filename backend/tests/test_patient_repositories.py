"""Unit and live tests for the patient registry and IGraph repository contracts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import pytest

from backend.identity_tenant import repositories as identity
from backend.patient_management import repositories as graph


@pytest.fixture
def projection():
    """Provide a valid patient projection for graph repository tests."""
    return {
        "public_uuid": str(uuid4()), "full_name": "Projection Test Patient",
        "date_of_birth": date(2000, 5, 4), "gender": "test", "phone": "555-0174",
        "created_by_tenant_id": 12, "created_by_user_id": 19,
        "created_at": datetime(2026, 11, 29, 10, tzinfo=timezone.utc), "projection_revision": 1,
    }


@pytest.fixture
def identifier():
    """Provide a synthetic identifier pair for graph writes."""
    return {"id_type": "NationalID", "id_value": uuid4().hex}


@pytest.fixture
def repository(graph_schema):
    """Bind the graph repository to the initialized fixture schema."""
    return graph.PatientGraphRepository()


@pytest.mark.parametrize("field, value", [
    ("public_uuid", "invalid-uuid"), ("date_of_birth", "2000-05-04"),
    ("created_at", datetime(2026, 11, 29)), ("graph_extra", "unexpected"),
    ("projection_revision", True), ("projection_revision", 0),
])
def test_invalid_patient_projection_rejected_before_connecting(monkeypatch, projection, field, value):
    """Verify that invalid patient projection rejected before connecting."""
    driver = Mock()
    monkeypatch.setattr(graph, "open_graph_driver", driver)
    with pytest.raises(ValueError):
        graph.PatientGraphRepository().apply_projection(projection | {field: value}, [])
    driver.assert_not_called()


def test_missing_fields_and_invalid_identifiers_are_rejected(monkeypatch, projection, identifier):
    """Verify that missing fields and invalid identifiers are rejected."""
    driver = Mock()
    monkeypatch.setattr(graph, "open_graph_driver", driver)
    repository = graph.PatientGraphRepository()
    missing = projection.copy()
    del missing["gender"]
    with pytest.raises(ValueError):
        repository.apply_projection(missing, [])
    with pytest.raises(ValueError):
        repository.apply_projection(projection, [{"id_type": "Passport"}])
    with pytest.raises(ValueError):
        repository.apply_projection(projection, [identifier, identifier])
    driver.assert_not_called()


def test_search_requires_a_criterion_and_complete_identifier_pair(monkeypatch):
    """Verify that search requires a criterion and complete identifier pair."""
    driver = Mock()
    monkeypatch.setattr(graph, "open_graph_driver", driver)
    repository = graph.PatientGraphRepository()
    with pytest.raises(ValueError):
        repository.search_patients()
    with pytest.raises(ValueError):
        repository.search_patients(id_type="NationalID")
    driver.assert_not_called()


@pytest.mark.live_databases
def test_igraph_search_supports_all_criteria_and_rejects_stale_revisions(repository, projection, identifier):
    """Verify that IGraph search supports all criteria and rejects stale revisions."""
    public_uuid = projection["public_uuid"]
    assert repository.get_patient(public_uuid) is None
    assert repository.apply_projection(projection, [identifier]) == 1
    assert repository.get_patient(public_uuid) == projection
    assert repository.list_identifiers(public_uuid) == [identifier]
    for key in ("public_uuid", "full_name", "date_of_birth", "phone"):
        assert public_uuid in {entry["public_uuid"] for entry in repository.search_patients(**{key: projection[key]})}
    assert repository.search_patients(**identifier) == [projection]
    assert repository.search_patients(**(identifier | {"id_type": "Passport"})) == []
    assert repository.search_patients(public_uuid=public_uuid, phone="wrong") == []

    passport = {"id_type": "Passport", "id_value": uuid4().hex}
    newer = projection | {"projection_revision": 2, "phone": "555-0175"}
    assert repository.apply_projection(newer, [identifier, passport]) == 2
    assert repository.apply_projection(projection, [identifier]) == 2
    assert repository.apply_projection(newer | {"phone": "stale-data"}, [identifier]) == 2
    assert repository.get_patient(public_uuid) == newer
    assert repository.list_identifiers(public_uuid) == [identifier, passport]


@pytest.mark.live_databases
def test_identifier_claim_conflict_rolls_back_whole_projection(repository, projection, identifier):
    """Verify that identifier claim conflict rolls back whole projection."""
    assert repository.apply_projection(projection, [identifier]) == 1
    second = projection | {"public_uuid": str(uuid4())}
    new_pair = {"id_type": "AAA", "id_value": uuid4().hex}
    with pytest.raises(ValueError, match="owner"):
        repository.apply_projection(second, [new_pair, identifier])
    assert repository.get_patient(second["public_uuid"]) is None
    assert repository.search_patients(**new_pair) == []
    assert repository.search_patients(**identifier) == [projection]
    with pytest.raises(ValueError, match="omit"):
        repository.apply_projection(projection | {"projection_revision": 2}, [])
    assert repository.get_patient(projection["public_uuid"])["projection_revision"] == 1


@pytest.mark.live_databases
def test_concurrent_graph_revisions_and_single_owner(repository, projection, identifier):
    """Verify that concurrent graph revisions and single owner."""
    public_uuid = projection["public_uuid"]
    gate = Barrier(2)

    def update(properties):
        """Attempt to apply a competing patient revision."""
        gate.wait(timeout=10)
        return repository.apply_projection(properties, [identifier])

    with ThreadPoolExecutor(max_workers=2) as pool:
        older = pool.submit(update, projection)
        newer_snapshot = projection | {"projection_revision": 2, "phone": "555-0194"}
        newer = pool.submit(update, newer_snapshot)
        assert newer.result(timeout=45) == 2
        assert older.result(timeout=45) in (1, 2)
    assert repository.get_patient(public_uuid) == newer_snapshot
    assert repository.list_identifiers(public_uuid) == [identifier]

    shared = {"id_type": "Passport", "id_value": uuid4().hex}
    gate.reset()

    def claim(candidate):
        """Attempt to claim the same identifier from another patient."""
        gate.wait(timeout=10)
        try:
            repository.apply_projection(candidate, [shared])
        except ValueError as exc:
            assert "owner" in str(exc)
            return False
        return True

    choices = [projection | {"public_uuid": str(uuid4())} for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, choices, timeout=45))
    assert results.count(True) == 1
    winner = choices[results.index(True)]
    loser = choices[results.index(False)]
    assert repository.search_patients(**shared) == [winner]
    assert repository.get_patient(loser["public_uuid"]) is None


@pytest.mark.live_databases
def test_actual_registry_pending_and_confirmed_are_readable_independently(migrated_sql, registry_patient_factory, repository, identifier):
    """Verify that actual registry pending and confirmed are readable independently."""
    registry = identity.PatientRegistryRepository(using=migrated_sql.alias)
    patient = registry_patient_factory()
    registry.add_identifier(patient.public_uuid, identifier["id_type"], identifier["id_value"])
    snapshot = registry.read_projection(patient.public_uuid)
    assert repository.get_patient(patient.public_uuid) is None
    assert registry.pending_patient_uuids() == [patient.public_uuid]
    properties = {
        "public_uuid": str(snapshot.public_uuid), "full_name": snapshot.full_name,
        "date_of_birth": snapshot.date_of_birth, "gender": snapshot.gender, "phone": snapshot.phone,
        "created_by_tenant_id": snapshot.created_by_tenant_id, "created_by_user_id": snapshot.created_by_user_id,
        "created_at": snapshot.created_at, "projection_revision": snapshot.revision,
    }
    pairs = [{"id_type": kind, "id_value": value} for kind, value in snapshot.identifiers]
    assert repository.apply_projection(properties, pairs) == snapshot.revision
    assert registry.pending_patient_uuids() == [patient.public_uuid]
    assert repository.get_patient(patient.public_uuid) == properties
    assert repository.search_patients(**identifier)[0]["public_uuid"] == str(patient.public_uuid)
    assert registry.confirm_revision(patient.public_uuid, snapshot.revision)
    assert registry.pending_patient_uuids() == []
