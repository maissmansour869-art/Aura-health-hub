"""Smoke tests for the Patient Management graph driver configuration."""

from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.urls import get_resolver, resolve, reverse

from backend.patient_management import repositories
from backend.patient_management.repositories import open_graph_driver


@pytest.mark.parametrize(("name", "suffix"), [
    ("patient-search", "search/"),
    ("patient-register", ""),
    ("patient-detail", "08e404e7-9ab4-4bb7-975c-8aa64d35d20e/"),
    ("patient-identifier", "08e404e7-9ab4-4bb7-975c-8aa64d35d20e/identifiers/"),
    ("patient-account", "08e404e7-9ab4-4bb7-975c-8aa64d35d20e/account/"),
])
def test_patient_routes_are_owned_by_patient_management(name, suffix):
    """Keep the public patient paths and names under the Patient Management URLconf."""
    (api_mount,) = get_resolver().url_patterns
    (patient_routes,) = (
        route for route in api_mount.url_patterns
        if route.urlconf_name.__name__ == "backend.patient_management.urls"
    )
    assert name in {pattern.name for pattern in patient_routes.url_patterns}
    url = f"/api/v1/patients/{suffix}"
    match = resolve(url)
    assert match.func.cls.__module__ == "backend.patient_management.controllers"
    assert reverse(name, kwargs=match.kwargs) == url


def test_neo4j_connection_is_disabled_in_tests():
    """Verify that Neo4j connection is disabled in tests."""
    with pytest.raises(ImproperlyConfigured, match="Neo4j requires"):
        open_graph_driver()


def test_neo4j_driver_uses_configured_connection_parameters(settings):
    """Verify that Neo4j driver uses configured connection parameters."""
    settings.NEO4J_URI = "neo4j+s://example.invalid"
    settings.NEO4J_USERNAME = "test-user"
    settings.NEO4J_PASSWORD = "test-placeholder"

    with patch("backend.patient_management.repositories.GraphDatabase.driver") as build_driver:
        assert open_graph_driver() is build_driver.return_value

    build_driver.assert_called_once_with(
        "neo4j+s://example.invalid",
        auth=("test-user", "test-placeholder"),
        connection_timeout=5,
    )


def test_graph_repository_reuses_driver_between_sessions(settings, monkeypatch):
    """Open fresh sessions on a shared connection pool and close it at shutdown."""
    settings.NEO4J_DATABASE = "test-database"
    settings.NEO4J_URI = "bolt+s://test.example"
    monkeypatch.setattr(repositories, "_graph_pool", None, raising=False)
    with patch.object(repositories, "open_graph_driver") as open_driver:
        with repositories._graph_session():
            pass
        with repositories._graph_session():
            pass
        open_driver.assert_called_once_with()
        driver = open_driver.return_value
        assert driver.session.call_count == 2
        driver.close.assert_not_called()
        repositories.close_graph_pool()
        driver.close.assert_called_once_with()
