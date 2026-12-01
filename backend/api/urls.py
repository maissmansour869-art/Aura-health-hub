"""Versioned routes for the REST API component."""

from django.urls import include, path


urlpatterns = [
    path("", include("backend.identity_tenant.urls")),
    path("", include("backend.access_control.urls")),
    path("", include("backend.patient_management.urls")),
    path("", include("backend.audit.urls")),
]
