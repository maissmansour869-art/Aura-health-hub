"""Sprint 1 identity and tenant REST routes."""

from django.urls import path

from . import controllers


urlpatterns = [
    path("auth/login/", controllers.LoginController.as_view(), name="login"),
    path("auth/mfa/enroll/", controllers.MfaEnrollmentController.as_view(), name="mfa-enroll"),
    path("auth/mfa/verify/", controllers.MfaVerificationController.as_view(), name="mfa-verify"),
    path("auth/logout/", controllers.LogoutController.as_view(), name="logout"),
    path("auth/me/", controllers.CurrentUserController.as_view(), name="current-user"),
    path("auth/sessions/", controllers.SessionController.as_view(), name="sessions"),
    path("tenants/", controllers.TenantController.as_view(), name="tenants"),
    path("tenants/<str:public_uuid>/", controllers.TenantDetailController.as_view(), name="tenant-detail"),
    path("users/", controllers.StaffController.as_view(), name="users"),
    path("users/<str:public_uuid>/", controllers.StaffDetailController.as_view(), name="user-detail"),
]
