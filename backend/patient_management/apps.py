"""Django registration for Patient Management's schema command."""

from django.apps import AppConfig


class PatientManagementConfig(AppConfig):
    """Register the Patient Management Django app."""
    name = "backend.patient_management"
    label = "patient_management"
    verbose_name = "Patient Management"
