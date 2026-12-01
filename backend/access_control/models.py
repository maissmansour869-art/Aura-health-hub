"""Role catalog and role assignment persistence."""

from django.db import models


class Role(models.Model):
    """Represent an approved role in the database-backed catalog."""
    role_id = models.AutoField(primary_key=True)
    name = models.TextField(unique=True)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "role"


class UserRole(models.Model):
    """Join accounts to roles while preventing duplicate assignments."""
    pk = models.CompositePrimaryKey("user_id", "role_id")
    user = models.ForeignKey("identity_tenant.UserAccount", on_delete=models.PROTECT, db_index=False)
    role = models.ForeignKey(Role, on_delete=models.PROTECT)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "user_role"
