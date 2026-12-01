"""Role grants and MFA session rules for approved Sprint 1 operations."""

from enum import Enum, auto
from types import MappingProxyType


DOCTOR = "Doctor"
PATIENT = "Patient"
PHARMACIST = "Pharmacist"
INSURANCE = "Insurance Reader"
TENANT_ADMIN = "Tenant Administrator"
SYSTEM_ADMIN = "System Administrator"
STAFF = frozenset({DOCTOR, PHARMACIST, INSURANCE, TENANT_ADMIN, SYSTEM_ADMIN})
ADMIN = frozenset({SYSTEM_ADMIN, TENANT_ADMIN})
APPROVED_ROLES = STAFF | {PATIENT}


class Permission(Enum):
    """Identify protected operations at the service boundary."""

    MANAGE_TENANTS = auto()
    LIST_ROLES = auto()
    MANAGE_USERS = auto()
    PROVISION_PATIENT_ACCOUNT = auto()
    SEARCH_PATIENTS = auto()
    READ_PATIENT = auto()
    REGISTER_PATIENT = auto()
    ADD_PATIENT_IDENTIFIER = auto()
    READ_AUDIT_LOGS = auto()
    ENROLL_MFA = auto()
    VERIFY_MFA = auto()
    LOGOUT = auto()
    LIST_SESSIONS = auto()


# An empty role set grants the operation to any authenticated account. Services
# apply resource scope and verify the current persisted MFA state where required.
PERMISSION_ROLES = MappingProxyType({
    Permission.MANAGE_TENANTS: frozenset({SYSTEM_ADMIN}),
    Permission.LIST_ROLES: ADMIN,
    Permission.MANAGE_USERS: ADMIN,
    Permission.PROVISION_PATIENT_ACCOUNT: ADMIN,
    Permission.SEARCH_PATIENTS: frozenset({DOCTOR}),
    Permission.READ_PATIENT: frozenset({DOCTOR, PATIENT}),
    Permission.REGISTER_PATIENT: frozenset({DOCTOR}),
    Permission.ADD_PATIENT_IDENTIFIER: frozenset({DOCTOR}),
    Permission.READ_AUDIT_LOGS: ADMIN,
    # FR-59 also allows patients to opt into MFA.
    Permission.ENROLL_MFA: APPROVED_ROLES,
    Permission.VERIFY_MFA: frozenset(),
    Permission.LOGOUT: frozenset(),
    Permission.LIST_SESSIONS: frozenset(),
})

_MFA_PENDING_PERMISSIONS = frozenset({
    Permission.ENROLL_MFA, Permission.VERIFY_MFA, Permission.LOGOUT,
})


def allows_pending_mfa(permission: Permission) -> bool:
    """Return whether authentication may admit a limited session to an operation."""
    return permission in _MFA_PENDING_PERMISSIONS
