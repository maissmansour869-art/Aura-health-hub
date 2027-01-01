"""Additional patient routes for the first Sprint 2 clinical workflows."""

from django.urls import path

from .controllers import (
    ClinicalAttachmentController, ClinicalResultCreateController, ClinicalEntryController, ClinicalEntryCreateController, ClinicalEntryDetailController,
    MedicalSummaryController, MedicalTimelineController, ReferenceCodeController,
    ReferenceCodeDetailController, ReferenceCodeSetController, ReferenceCodeSetDetailController,
)


urlpatterns = [
    path("attachments/<str:uuid>/", ClinicalAttachmentController.as_view(), name="clinical-attachment"),
    path("reference-code-sets/", ReferenceCodeSetController.as_view(), name="reference-code-sets"),
    path("reference-code-sets/<str:uuid>/", ReferenceCodeSetDetailController.as_view(), name="reference-code-set"),
    path("reference-code-sets/<str:uuid>/codes/", ReferenceCodeController.as_view(), name="reference-code-set-codes"),
    path("reference-codes/<str:uuid>/", ReferenceCodeDetailController.as_view(), name="reference-code"),
    path("clinical-entries/<str:public_uuid>/sign/", ClinicalEntryController.as_view({"post": "sign"}),
         name="clinical-sign"),
    path("clinical-entries/<str:public_uuid>/corrections/", ClinicalEntryController.as_view({"post": "correct"}),
         name="clinical-correction"),
    path("clinical-entries/<str:public_uuid>/versions/", ClinicalEntryController.as_view({"get": "versions"}),
         name="clinical-versions"),
    path("clinical-entries/<str:public_uuid>/", ClinicalEntryDetailController.as_view(), name="clinical-entry-detail"),
    path("patients/<str:public_uuid>/summary/", MedicalSummaryController.as_view(), name="medical-summary"),
    path("patients/<str:public_uuid>/timeline/", MedicalTimelineController.as_view(), name="medical-timeline"),
    path("patients/<str:public_uuid>/lab-results/",
         ClinicalResultCreateController.as_view(entry_type="laboratory_result"), name="clinical-lab-result-create"),
    path("patients/<str:public_uuid>/imaging-results/",
         ClinicalResultCreateController.as_view(entry_type="imaging_result"), name="clinical-imaging-result-create"),
    path("patients/<str:public_uuid>/encounters/", ClinicalEntryCreateController.as_view(entry_type="encounter"),
         name="clinical-encounter-create"),
    path("patients/<str:public_uuid>/allergies/", ClinicalEntryCreateController.as_view(entry_type="allergy"),
         name="clinical-allergy-create"),
    path("patients/<str:public_uuid>/chronic-conditions/",
         ClinicalEntryCreateController.as_view(entry_type="chronic_condition"), name="clinical-condition-create"),
]
