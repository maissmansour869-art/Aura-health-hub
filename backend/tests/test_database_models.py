"""Verify Django's model state against the approved Sprint 1 ERD."""

from uuid import UUID

import pytest
from django.apps import apps
from django.core.checks import ERROR, run_checks
from django.core.exceptions import FieldDoesNotExist
from django.db import models


TABLES = {
    "identity_tenant.Tenant": ("tenant", "tenant_id", {
        models.UUIDField: "public_uuid",
        models.TextField: "name status",
        models.CharField: "tenant_type",
        models.IntegerField: "session_timeout_min max_failed_attempts",
        models.DateTimeField: "created_at",
    }),
    "identity_tenant.Patient": ("patient", "patient_id", {
        models.UUIDField: "public_uuid registration_key",
        models.ForeignKey: "created_by_tenant_id created_by_user_id",
        models.TextField: "full_name gender phone",
        models.DateField: "date_of_birth",
        models.DateTimeField: "created_at",
        models.CharField: "registration_request_hash",
        models.IntegerField: "graph_revision graph_synced_revision",
    }),
    "identity_tenant.PatientIdentifier": ("patient_identifier", "identifier_id", {
        models.ForeignKey: "patient_id",
        models.TextField: "id_type id_value",
    }),
    "identity_tenant.UserAccount": ("user_account", "user_id", {
        models.UUIDField: "public_uuid",
        models.ForeignKey: "tenant_id",
        models.OneToOneField: "patient_id",
        models.TextField: "full_name email password_hash status",
        models.IntegerField: "failed_attempts",
        models.DateTimeField: "locked_until created_at",
    }),
    "identity_tenant.MfaCredential": ("mfa_credential", "credential_id", {
        models.ForeignKey: "user_id",
        models.TextField: "type secret_encrypted status",
        models.DateTimeField: "created_at",
        models.BigIntegerField: "last_used_step",
    }),
    "identity_tenant.Session": ("session", "session_id", {
        models.ForeignKey: "user_id",
        models.TextField: "token_hash revoke_reason",
        models.DateTimeField: "issued_at last_activity_at expires_at revoked_at",
        models.BooleanField: "mfa_pending",
    }),
    "access_control.Role": ("role", "role_id", {models.TextField: "name"}),
    "access_control.UserRole": ("user_role", None, {models.ForeignKey: "user_id role_id"}),
    "audit.AuditLogEntry": ("audit_log_entry", "audit_id", {
        models.ForeignKey: "tenant_id user_id",
        models.TextField: "action entity entity_id outcome ip_address",
        models.DateTimeField: "created_at",
    }),
}
NULLABLE_COLUMNS = {
    "mfa_credential": {"last_used_step"},
    "user_account": {"tenant_id", "patient_id", "full_name", "locked_until"},
    "session": {"revoked_at", "revoke_reason"},
    "audit_log_entry": {"tenant_id", "user_id"},
}
UNIQUE_COLUMNS = {
    "tenant": {"public_uuid"},
    "patient": {"public_uuid"},
    "user_account": {"public_uuid", "patient_id", "email"},
    "session": {"token_hash"},
    "role": {"name"},
}
CHARACTER_LIMITS = {
    "tenant": {"tenant_type": 9},
    "patient": {"registration_request_hash": 64},
}


@pytest.mark.parametrize("label", TABLES)
def test_models_match_the_revised_erd_tables(label):
    """Verify that models match the revised ERD tables."""
    meta = apps.get_model(label)._meta
    table, pk, fields_by_type = TABLES[label]
    assert meta.db_table == table
    columns = {field.column: field for field in meta.local_fields if field.concrete}
    expected = {name: field_type for field_type, names in fields_by_type.items() for name in names.split()}
    if pk:
        expected[pk] = models.AutoField
        assert meta.pk.column == pk
    else:
        assert isinstance(meta.pk, models.CompositePrimaryKey)
        assert meta.pk.field_names == ("user_id", "role_id")
        with pytest.raises(FieldDoesNotExist):
            meta.get_field("id")
    assert {name: type(field) for name, field in columns.items()} == expected
    assert {name for name, field in columns.items() if field.null} == NULLABLE_COLUMNS.get(table, set())
    assert {name for name, field in columns.items() if field.unique and not field.primary_key} == (
        UNIQUE_COLUMNS.get(table, set())
    )
    assert {name: field.max_length for name, field in columns.items() if isinstance(field, models.CharField)} == (
        CHARACTER_LIMITS.get(table, {})
    )


@pytest.mark.parametrize(
    "label, field, parent",
    [
        ("identity_tenant.Patient", "created_by_tenant", "identity_tenant.Tenant"),
        ("identity_tenant.Patient", "created_by_user", "identity_tenant.UserAccount"),
        ("identity_tenant.PatientIdentifier", "patient", "identity_tenant.Patient"),
        ("identity_tenant.UserAccount", "tenant", "identity_tenant.Tenant"),
        ("identity_tenant.UserAccount", "patient", "identity_tenant.Patient"),
        ("identity_tenant.MfaCredential", "user", "identity_tenant.UserAccount"),
        ("identity_tenant.Session", "user", "identity_tenant.UserAccount"),
        ("access_control.UserRole", "user", "identity_tenant.UserAccount"),
        ("access_control.UserRole", "role", "access_control.Role"),
        ("audit.AuditLogEntry", "tenant", "identity_tenant.Tenant"),
        ("audit.AuditLogEntry", "user", "identity_tenant.UserAccount"),
    ],
)
def test_foreign_keys_protect_existing_records(label, field, parent):
    """Verify that foreign keys protect existing records."""
    relation = apps.get_model(label)._meta.get_field(field)
    assert relation.related_model is apps.get_model(parent)
    assert relation.remote_field.on_delete is models.PROTECT


@pytest.mark.parametrize("label", ["identity_tenant.Tenant", "identity_tenant.UserAccount", "identity_tenant.Patient"])
def test_public_uuid_defaults_generate_version_four_uuids(label):
    """Verify that public UUID defaults generate version four UUIDs."""
    entity = apps.get_model(label)
    uuid = entity().public_uuid
    assert isinstance(uuid, UUID) and uuid.version == 4
    assert uuid != entity().public_uuid


def test_patient_and_account_defaults_and_constraints():
    """Verify that patient and account defaults and constraints."""
    patient = apps.get_model("identity_tenant.Patient")
    assert (patient().graph_revision, patient().graph_synced_revision) == (1, 0)
    assert patient().created_at.tzinfo is not None
    retry_key, revision_check = patient._meta.constraints
    assert retry_key.fields == ("created_by_tenant", "created_by_user", "registration_key")
    assert isinstance(revision_check, models.CheckConstraint)
    assert patient._meta.indexes[0].condition is not None

    account = apps.get_model("identity_tenant.UserAccount")
    assert account().failed_attempts == 0


def test_operational_constraints_and_indexes():
    """Verify that operational constraints and indexes."""
    identifier = apps.get_model("identity_tenant.PatientIdentifier")
    assert identifier._meta.constraints[0].fields == ("id_type", "id_value")

    tenant = apps.get_model("identity_tenant.Tenant")
    assert {value for value, _ in tenant._meta.get_field("tenant_type").choices} == {
        "Hospital", "Clinic", "Pharmacy", "Insurance"
    }
    assert len([constraint for constraint in tenant._meta.constraints if isinstance(constraint, models.CheckConstraint)]) == 3

    session = apps.get_model("identity_tenant.Session")
    assert session._meta.indexes[0].fields == ["user", "expires_at"]

    audit = apps.get_model("audit.AuditLogEntry")
    assert {tuple(index.fields) for index in audit._meta.indexes} == {("-created_at",), ("tenant", "-created_at")}


def test_model_relationships_pass_django_system_checks():
    """Verify that model relationships pass Django system checks."""
    assert [issue for issue in run_checks() if issue.level >= ERROR] == []
