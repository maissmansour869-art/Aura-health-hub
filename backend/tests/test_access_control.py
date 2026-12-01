"""Tests for Access Control routing, role grants, and resource scope."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.urls import get_resolver

from backend.access_control.permissions import Permission
from backend.access_control.services import AccessService, Principal
from backend.aura_health_hub.errors import ServiceError


def test_api_mount_includes_access_control():
    """Mount Access Control without registering patient routes under it."""
    (api_mount,) = get_resolver().url_patterns
    (access_routes,) = (
        route for route in api_mount.url_patterns
        if route.urlconf_name.__name__ == "backend.access_control.urls"
    )
    assert all(not str(route.pattern).startswith("patients/") for route in access_routes.url_patterns)


@pytest.mark.parametrize(("role", "allowed"), [
    ("System Administrator", "MANAGE_TENANTS LIST_ROLES MANAGE_USERS PROVISION_PATIENT_ACCOUNT READ_AUDIT_LOGS ENROLL_MFA"),
    ("Tenant Administrator", "LIST_ROLES MANAGE_USERS PROVISION_PATIENT_ACCOUNT READ_AUDIT_LOGS ENROLL_MFA"),
    ("Doctor", "SEARCH_PATIENTS READ_PATIENT REGISTER_PATIENT ADD_PATIENT_IDENTIFIER ENROLL_MFA"),
    ("Patient", "READ_PATIENT ENROLL_MFA"),
    ("Pharmacist", "ENROLL_MFA"),
    ("Insurance Reader", "ENROLL_MFA"),
    ("Unrecognized Role", ""),
])
def test_sprint1_role_permission_matrix(role, allowed):
    """Apply the Sprint 1 grants through the shared service gate for each role."""
    access = AccessService()
    actor = Principal(SimpleNamespace(), frozenset({role}), mfa_pending=False)
    expected = set(allowed.split()) | {"LOGOUT", "LIST_SESSIONS"}
    for permission in Permission:
        if permission is Permission.VERIFY_MFA:
            continue
        if permission.name in expected:
            access.require_permission(actor, permission)
        else:
            with pytest.raises(ServiceError) as denied:
                access.require_permission(actor, permission)
            assert denied.value.code == "FORBIDDEN_ROLE"


def test_pending_mfa_permissions_are_limited_to_mfa_and_logout():
    """Keep a pending bearer session restricted until verification completes."""
    access = AccessService()
    actor = Principal(SimpleNamespace(), frozenset({"Doctor"}), mfa_pending=True)
    for permission in Permission:
        if permission in {Permission.ENROLL_MFA, Permission.VERIFY_MFA, Permission.LOGOUT}:
            access.require_permission(actor, permission)
        else:
            with pytest.raises(ServiceError) as denied:
                access.require_permission(actor, permission)
            assert denied.value.code == "MFA_REQUIRED"


def test_mfa_verification_permission_requires_a_pending_session():
    """Deny repeat verification for an already active bearer session."""
    actor = Principal(SimpleNamespace(), frozenset({"Doctor"}), mfa_pending=False)
    with pytest.raises(ServiceError) as denied:
        AccessService().require_permission(actor, Permission.VERIFY_MFA)
    assert denied.value.code == "TOKEN_INVALID"


def test_patient_and_tenant_permissions_keep_resource_scope():
    """Apply ownership checks after granting the corresponding role permission."""
    access = AccessService()
    patient_uuid = uuid4()
    patient = Principal(SimpleNamespace(patient_id=1, patient=SimpleNamespace(public_uuid=patient_uuid)),
                        frozenset({"Patient"}), mfa_pending=False)
    access.patient_detail(patient, patient_uuid)
    with pytest.raises(ServiceError) as denied:
        access.patient_detail(patient, uuid4())
    assert denied.value.code == "TENANT_SCOPE_VIOLATION"

    admin = Principal(SimpleNamespace(tenant_id=7), frozenset({"Tenant Administrator"}), mfa_pending=False)
    assert access.admin_scope(admin, Permission.READ_AUDIT_LOGS) == 7
    system_admin = Principal(SimpleNamespace(tenant_id=None), frozenset({"System Administrator"}), mfa_pending=False)
    assert access.admin_scope(system_admin, Permission.READ_AUDIT_LOGS) is None
