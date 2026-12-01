"""Sprint 1 role routes owned by Access Control."""

from django.urls import path

from .controllers import RoleController


urlpatterns = [path("roles/", RoleController.as_view(), name="roles")]
