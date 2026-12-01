"""Facility types shared by the API, services, and persistence."""

from django.db.models import TextChoices


class TenantType(TextChoices):
    """Enumerate the four facility types supported by Sprint 1."""
    HOSPITAL = "Hospital"
    CLINIC = "Clinic"
    PHARMACY = "Pharmacy"
    INSURANCE = "Insurance"
