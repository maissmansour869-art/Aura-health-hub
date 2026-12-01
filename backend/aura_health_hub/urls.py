"""Root URL configuration."""

from django.urls import include, path


urlpatterns = [path("api/v1/", include("backend.api.urls"))]

# Keep Django-level routing and processing failures on the same JSON contract.
handler400 = "backend.api.controllers.bad_request"
handler403 = "backend.api.controllers.forbidden"
handler404 = "backend.api.controllers.not_found"
handler500 = "backend.api.controllers.server_error"
