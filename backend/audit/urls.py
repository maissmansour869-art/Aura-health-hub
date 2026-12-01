"""Read-only Sprint 1 audit route."""

from django.urls import path

from .controllers import AuditController


urlpatterns = [path("audit-logs/", AuditController.as_view(), name="audit-logs")]
