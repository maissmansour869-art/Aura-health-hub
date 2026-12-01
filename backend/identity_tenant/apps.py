"""Django registration for Identity & Tenant Management."""

from django.apps import AppConfig


class IdentityTenantConfig(AppConfig):
    """Register the Identity Tenant Django app."""
    name = "backend.identity_tenant"
    label = "identity_tenant"
    verbose_name = "Identity & Tenant Management"
