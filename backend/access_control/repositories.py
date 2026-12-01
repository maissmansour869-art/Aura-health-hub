"""Access Control's role persistence through the ISQL boundary."""

from collections.abc import Iterable

from django.db import DEFAULT_DB_ALIAS

from .models import Role, UserRole


class RoleRepository:
    """Manage the catalog and assignments owned by Access Control."""
    def __init__(self, *, using: str = DEFAULT_DB_ALIAS):
        """Bind the repository to the requested Django database alias."""
        self._roles = Role.objects.using(using)
        self._assignments = UserRole.objects.using(using)

    def roles_for_user(self, user_id: int) -> list[Role]:
        """Read the current role assignments for an account."""
        return list(self._roles.filter(userrole__user_id=user_id).order_by("pk"))

    def list_roles(self) -> list[Role]:
        """Read the available roles in stable identifier order."""
        return list(self._roles.order_by("pk"))

    def get_role(self, role_id: int) -> Role | None:
        """Resolve a role by its catalog identifier."""
        return self._roles.filter(pk=role_id).first()

    def find_role(self, name: str) -> Role | None:
        """Resolve an approved role by name."""
        return self._roles.filter(name=name).first()

    def assign_roles(self, user_id: int, role_ids: Iterable[int]) -> None:
        """Add distinct catalog roles, preserving any existing assignments."""
        distinct_ids = sorted(set(role_ids))
        if not distinct_ids:
            raise ValueError("At least one role is required when assigning roles.")
        self._assignments.bulk_create(
            [UserRole(user_id=user_id, role_id=role_id) for role_id in distinct_ids], ignore_conflicts=True,
        )

    def ensure_roles(self, names: Iterable[str]) -> None:
        """Create missing catalog entries without replacing assigned roles."""
        self._roles.bulk_create([Role(name=name) for name in sorted(names)], ignore_conflicts=True)

    def role_has_users(self, name: str) -> bool:
        """Serialize first-account bootstrap on the system role row."""
        role = self._roles.select_for_update().get(name=name)
        return self._assignments.filter(role_id=role.pk).exists()
