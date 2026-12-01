"""Django registration for Access Control."""

from django.apps import AppConfig


class AccessControlConfig(AppConfig):
    """Register the Access Control Django app."""
    name = "backend.access_control"
    label = "access_control"
    verbose_name = "Access Control"
