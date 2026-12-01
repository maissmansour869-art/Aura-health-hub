"""Sprint 1 patient routes owned by Patient Management."""

from django.urls import path

from . import controllers


urlpatterns = [
    path("patients/search/", controllers.PatientSearchController.as_view(), name="patient-search"),
    path("patients/", controllers.PatientRegistrationController.as_view(), name="patient-register"),
    path("patients/<str:public_uuid>/", controllers.PatientDetailController.as_view(), name="patient-detail"),
    path(
        "patients/<str:public_uuid>/identifiers/",
        controllers.PatientIdentifierController.as_view(),
        name="patient-identifier",
    ),
    path("patients/<str:public_uuid>/account/", controllers.PatientAccountController.as_view(), name="patient-account"),
]
