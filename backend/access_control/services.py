"""Sprint 1 role checks, tenant boundaries, and national-index access."""

from dataclasses import dataclass
from typing import Protocol

from django.db import DEFAULT_DB_ALIAS

from backend.aura_health_hub.errors import ServiceError
from .permissions import (
    ACCOUNT_ROLE_SCOPES, APPROVED_ROLES, DOCTOR, PATIENT, PERMISSION_ROLES, SYSTEM_ADMIN, TENANT_ADMIN,
    AccountRoleScope, Permission, allows_pending_mfa,
)
from .repositories import RoleRepository


@dataclass(frozen=True)
class Principal:
    """Account, current role names, and the state of the authenticated session."""

    user: object
    roles: frozenset[str]
    mfa_pending: bool
    token_hash: str | None = None
    session_id: int | None = None

    @property
    def is_authenticated(self):
        """Expose the verified session identity to the HTTP authentication adapter."""
        return True


class IAccess(Protocol):
    """Role, authorization, and tenant-scope interface for Sprint 1."""

    def require(self, actor, *roles, allow_pending=False):
        """Require an eligible session and at least one authorized role."""
        ...

    def require_permission(self, actor, permission: Permission):
        """Require the role and MFA session state granted to an operation."""
        ...

    def admin_scope(self, actor, permission: Permission = Permission.MANAGE_USERS):
        """Resolve the only tenant scope an administrator may query."""
        ...

    def patient_detail(self, actor, public_uuid):
        """Check permission to read the requested basic index record."""
        ...


class AccessService(IAccess):
    """Resolve database-backed role assignments and enforce Sprint 1 scope."""

    def __init__(self, *, using=DEFAULT_DB_ALIAS):
        """Bind Access Control to its role repository."""
        self.repository = RoleRepository(using=using)

    def principal(self, user, *, mfa_pending, token_hash=None, session_id=None):
        """Read current roles instead of trusting client or token claims."""
        roles = frozenset(role.name for role in self.repository.roles_for_user(user.pk))
        return Principal(user, roles, mfa_pending, token_hash, session_id)

    def require(self, actor, *roles, allow_pending=False):
        """Deny requests before data access if the session or roles are insufficient."""
        if actor.mfa_pending and not allow_pending:
            raise ServiceError("MFA_REQUIRED", "Complete MFA before accessing this resource.")
        if roles and actor.roles.isdisjoint(roles):
            raise ServiceError("FORBIDDEN_ROLE", "This operation is not permitted.")

    def require_permission(self, actor, permission: Permission):
        """Apply the operation's role grants through the existing RBAC check."""
        self.require(actor, *PERMISSION_ROLES[permission], allow_pending=allows_pending_mfa(permission))
        if permission is Permission.VERIFY_MFA and not actor.mfa_pending:
            raise ServiceError("TOKEN_INVALID", "Invalid MFA session.")

    def admin_scope(self, actor, permission: Permission = Permission.MANAGE_USERS):
        """Return explicit global scope only for a system administrator."""
        self.require_permission(actor, permission)
        if SYSTEM_ADMIN in actor.roles:
            return None
        return self.facility(actor)

    def facility(self, actor):
        """Require an assigned tenant for facility operations."""
        if actor.user.tenant_id is None:
            raise ServiceError("TENANT_SCOPE_VIOLATION", "This operation requires a facility.")
        return actor.user.tenant_id

    def patient_detail(self, actor, public_uuid):
        """Authorize basic index reads for facility Doctors and patients reading their own record."""
        self.require_permission(actor, Permission.READ_PATIENT)
        if DOCTOR in actor.roles:
            self.facility(actor)
            return
        if not actor.user.patient_id or actor.user.patient.public_uuid != public_uuid:
            raise ServiceError("TENANT_SCOPE_VIOLATION", "This operation is not permitted.")

    def list_roles(self, actor):
        """Expose the role catalog within the administrator's scope."""
        scope = self.admin_scope(actor, Permission.LIST_ROLES)
        permitted = APPROVED_ROLES
        if scope is not None:
            permitted -= {SYSTEM_ADMIN}
        return [role for role in self.repository.list_roles() if role.name in permitted]

    def staff_account_scope(self, actor) -> tuple[int | None, tuple[AccountRoleScope, ...]]:
        """Resolve the tenant boundary and target-role rules for account management."""
        tenant_id = self.admin_scope(actor, Permission.MANAGE_USERS)
        admin_role = SYSTEM_ADMIN if tenant_id is None else TENANT_ADMIN
        return tenant_id, ACCOUNT_ROLE_SCOPES[admin_role]

    def validate_staff_roles(self, role_ids, *, tenant_id, role_scope) -> frozenset[int]:
        """Resolve the complete role selection against the authorized creation scope."""
        allowed_names = next(
            (rule.creation_roles for rule in role_scope if rule.tenant_bound == (tenant_id is not None)),
            frozenset(),
        )
        ids = frozenset(role_ids)
        allowed = {role.pk for role in self.repository.list_roles() if role.name in allowed_names}
        if not ids or not ids <= allowed:
            raise ServiceError("VALIDATION_FAILED", "Select valid staff roles.", ["role_ids"])
        return ids

    def assign_staff_roles(self, user_id, validated_role_ids: frozenset[int]):
        """Persist the validated role selection for a newly created account."""
        self.repository.assign_roles(user_id, validated_role_ids)

    def assign_patient_role(self, user_id):
        """Assign the documented Patient role in the provisioning transaction."""
        role = self.repository.find_role(PATIENT)
        if role is None:
            raise ServiceError("SERVICE_UNAVAILABLE", "The Patient role is unavailable.")
        self.repository.assign_roles(user_id, [role.pk])

    def initialize_roles(self):
        """Seed the six approved roles for a new installation."""
        self.repository.ensure_roles(APPROVED_ROLES)

    def check_system_bootstrap(self):
        """Initialize roles and reserve the first System Administrator assignment."""
        self.initialize_roles()
        if self.repository.role_has_users(SYSTEM_ADMIN):
            raise ServiceError("ALREADY_EXISTS", "A system administrator already exists.")

    def assign_system_bootstrap(self, user_id):
        """Assign the approved system role after the bootstrap check."""
        role = self.repository.find_role(SYSTEM_ADMIN)
        self.repository.assign_roles(user_id, [role.pk])
