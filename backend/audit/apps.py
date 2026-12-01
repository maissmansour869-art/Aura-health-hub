"""Django registration for Audit."""

from django.apps import AppConfig


class AuditConfig(AppConfig):
    """Register the Audit Django app."""
    name = "backend.audit"
    label = "audit"
    verbose_name = "Audit"
