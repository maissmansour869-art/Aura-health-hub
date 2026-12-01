"""Smoke test for Audit registration."""

from django.apps import apps


def test_audit_app_is_registered():
    """Verify that audit app is registered."""
    config = apps.get_app_config("audit")
    assert config.name == "backend.audit"
    assert config.label == "audit"
