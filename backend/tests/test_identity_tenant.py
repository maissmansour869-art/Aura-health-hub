"""Smoke test for Identity & Tenant Management registration."""

from django.apps import apps


def test_identity_tenant_app_is_registered():
    """Verify that identity tenant app is registered."""
    config = apps.get_app_config("identity_tenant")
    assert config.name == "backend.identity_tenant"
    assert config.label == "identity_tenant"
