"""Smoke tests for Django and the versioned REST API configuration."""

from runpy import run_path

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.urls import get_resolver
from rest_framework.settings import api_settings
from rest_framework.test import APIClient

from backend.aura_health_hub import settings as settings_module


def test_versioned_api_mount_is_registered():
    """Verify that versioned API mount is registered."""
    (api_mount,) = get_resolver().url_patterns
    assert str(api_mount.pattern) == "api/v1/"
    assert api_mount.urlconf_name.__name__ == "backend.api.urls"


def test_rest_framework_uses_json():
    """Verify that rest framework uses json."""
    assert [renderer.format for renderer in api_settings.DEFAULT_RENDERER_CLASSES] == [
        "json"
    ]
    assert [parser.media_type for parser in api_settings.DEFAULT_PARSER_CLASSES] == [
        "application/json"
    ]


def test_postgresql_connections_are_disabled_in_tests():
    """Verify that PostgreSQL connections are disabled in tests."""
    with pytest.raises(ImproperlyConfigured):
        connection.ensure_connection()


def test_production_transport_defaults_redirect_http_and_verify_database_certificates(monkeypatch, settings):
    """Inspect production defaults without opening a connection to any deployed store."""
    monkeypatch.delenv("PYTEST_VERSION", raising=False)
    monkeypatch.setenv("DJANGO_DEBUG", "false")
    for variable in ("DJANGO_REQUIRE_HTTPS", "DJANGO_TRUST_TLS_PROXY", "POSTGRES_SSLMODE", "AURA_NEO4J_REQUIRE_TLS"):
        monkeypatch.delenv(variable, raising=False)
    deployment = run_path(settings_module.__file__)

    options = deployment["DATABASES"]["default"]["OPTIONS"]
    assert options["sslmode"] == "verify-full"
    assert options["ssl_min_protocol_version"] == "TLSv1.2"
    assert deployment["NEO4J_REQUIRE_TLS"]
    settings.SECURE_SSL_REDIRECT = deployment["SECURE_SSL_REDIRECT"]
    client = APIClient()
    response = client.get("/api/v1/roles/")
    assert response.status_code == 301
    assert response["Location"] == "https://testserver/api/v1/roles/"
    assert client.get("/api/v1/roles/", secure=True).status_code == 401



def test_unmatched_routes_use_the_shared_json_error_response():
    """Django routing errors should carry the API envelope and response headers."""
    response = APIClient().get("/api/v1/roles/missing/")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert response["X-Request-ID"] == error["request_id"]
    assert response["Cache-Control"] == "no-store"
