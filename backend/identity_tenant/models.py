"""Accounts, tenant policy, and the relational patient registry."""

from uuid import UUID, uuid4

from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class TenantType(models.TextChoices):
    """Enumerate the four facility types supported by Sprint 1."""
    HOSPITAL = "Hospital"
    CLINIC = "Clinic"
    PHARMACY = "Pharmacy"
    INSURANCE = "Insurance"


class Tenant(models.Model):
    """Store a facility, its lifecycle status, and its authentication thresholds."""
    tenant_id = models.AutoField(primary_key=True)
    public_uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    name = models.TextField()
    tenant_type = models.CharField(max_length=9, choices=TenantType.choices)
    status = models.TextField()
    session_timeout_min = models.IntegerField()
    max_failed_attempts = models.IntegerField()
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "tenant"
        constraints = [
            models.CheckConstraint(
                condition=Q(tenant_type__in=TenantType.values),
                name="tenant_type_valid",
            ),
            models.CheckConstraint(
                condition=Q(session_timeout_min__gt=0), name="tenant_session_timeout_positive"
            ),
            models.CheckConstraint(
                condition=Q(max_failed_attempts__gt=0), name="tenant_max_failed_attempts_positive"
            ),
        ]


class UserAccount(models.Model):
    """Store identity, tenant or patient ownership, and lockout state."""
    user_id = models.AutoField(primary_key=True)
    public_uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, null=True, blank=True)
    patient = models.OneToOneField(
        "Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="account"
    )
    full_name = models.TextField(null=True, blank=True)
    email = models.TextField(unique=True)
    password_hash = models.TextField()
    status = models.TextField()
    failed_attempts = models.IntegerField(default=0, db_default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "user_account"
        constraints = [
            models.CheckConstraint(
                condition=Q(failed_attempts__gte=0), name="user_account_failed_attempts_nonnegative"
            ),
        ]


class Patient(models.Model):
    """Store the identity-owned registry and the durable graph revision state."""
    patient_id = models.AutoField(primary_key=True)
    public_uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_by_tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    created_by_user = models.ForeignKey(
        UserAccount, on_delete=models.PROTECT, related_name="registered_patients"
    )
    full_name = models.TextField()
    date_of_birth = models.DateField()
    gender = models.TextField()
    phone = models.TextField()
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    registration_key = models.UUIDField(editable=False)
    registration_request_hash = models.CharField(max_length=64, editable=False)
    graph_revision = models.IntegerField(default=1, db_default=1)
    graph_synced_revision = models.IntegerField(default=0, db_default=0)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "patient"
        constraints = [
            models.UniqueConstraint(
                fields=("created_by_tenant", "created_by_user", "registration_key"),
                name="patient_registration_key_unique",
            ),
            models.CheckConstraint(
                condition=(
                    Q(graph_revision__gte=1)
                    & Q(graph_synced_revision__gte=0)
                    & Q(graph_synced_revision__lte=F("graph_revision"))
                ),
                name="patient_graph_revision_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["patient_id"],
                condition=Q(graph_synced_revision__lt=F("graph_revision")),
                name="patient_graph_pending_idx",
            ),
        ]


class PatientIdentifier(models.Model):
    """Reserve a globally unique identifier pair for the patient."""
    identifier_id = models.AutoField(primary_key=True)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="identifiers")
    id_type = models.TextField()
    id_value = models.TextField()

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "patient_identifier"
        constraints = [
            models.UniqueConstraint(
                fields=("id_type", "id_value"), name="patient_identifier_pair_unique"
            ),
        ]


class MfaCredential(models.Model):
    """Encrypted TOTP enrollment and the most recent counter accepted for it."""

    credential_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(UserAccount, on_delete=models.PROTECT)
    type = models.TextField()
    secret_encrypted = models.TextField()
    status = models.TextField()
    last_used_step = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "mfa_credential"


class Session(models.Model):
    """Server-side bearer session with a persisted MFA gate."""

    session_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(UserAccount, on_delete=models.PROTECT, db_index=False)
    token_hash = models.TextField(unique=True)
    mfa_pending = models.BooleanField(default=False)
    issued_at = models.DateTimeField()
    last_activity_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.TextField(null=True, blank=True)

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "session"
        indexes = [models.Index(fields=["user", "expires_at"], name="session_user_expiry_idx")]

class RequestQuota(models.Model):
    """A shared fixed-window counter keyed by a digest rather than raw identity data."""

    key = models.CharField(max_length=64, primary_key=True)
    window_end = models.BigIntegerField(db_index=True)
    count = models.PositiveIntegerField()

    class Meta:
        """Define the persisted table, indexes, and integrity rules."""
        db_table = "request_quota"
