"""DB-05 migration lifecycle and constraints on the disposable PostgreSQL database."""

from io import StringIO

import pytest
from django.apps import apps
from django.core.management import call_command
from django.db import IntegrityError, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from backend.access_control.models import Role, UserRole
from backend.audit.models import AuditLogEntry
from backend.identity_tenant.models import Patient, PatientIdentifier, Session, Tenant, UserAccount


pytestmark = pytest.mark.live_databases
APP_LABELS = {"identity_tenant", "access_control", "audit"}
TABLES = {
    "tenant", "user_account", "patient", "patient_identifier", "session", "mfa_credential", "request_quota",
    "role", "user_role", "audit_log_entry",
}


def schema_tables(connection):
    """Return table names visible to the isolated SQL login."""
    return set(connection.introspection.table_names()) - {"django_migrations"}


def test_migrate_empty_database_reverse_and_reapply(postgresql_connection, unapply_postgresql_schema):
    """Apply, reverse, and reapply every migration on an empty PostgreSQL database."""
    connection = postgresql_connection
    assert schema_tables(connection) == set()
    graph = MigrationExecutor(connection).loader.graph
    assert {app for app, _ in graph.leaf_nodes()} == APP_LABELS
    for dependent in ("access_control", "audit"):
        initial = graph.node_map[dependent, "0001_initial"]
        assert {parent.key for parent in initial.parents} == {("identity_tenant", "0001_initial")}

    try:
        for _ in range(2):
            call_command("migrate", database=connection.alias, interactive=False, verbosity=0)
            assert schema_tables(connection) == TABLES
            call_command("migrate", database=connection.alias, check=True, verbosity=0)
            unapply_postgresql_schema()
            assert schema_tables(connection) == set()
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regprocedure('reject_audit_log_entry_mutation()')")
                assert cursor.fetchone() == (None,)
    finally:
        unapply_postgresql_schema()


def test_foundation_session_requires_new_login_after_mfa_migration(postgresql_connection, unapply_postgresql_schema):
    """An old bearer session cannot acquire authenticated MFA state from a column default."""
    connection = postgresql_connection
    target = [("identity_tenant", "0001_initial")]
    try:
        executor = MigrationExecutor(connection)
        executor.migrate(target)
        historical = executor.loader.project_state(target).apps
        user = historical.get_model("identity_tenant", "UserAccount").objects.using(connection.alias).create(
            email="legacy@example.invalid", password_hash="fixture", status="Active",
        )
        at = timezone.now()
        historical_session = historical.get_model("identity_tenant", "Session")
        old_session = historical_session.objects.using(connection.alias).create(
            user_id=user.pk, token_hash="historical-token-digest", issued_at=at,
            last_activity_at=at, expires_at=at,
        )

        call_command("migrate", database=connection.alias, interactive=False, verbosity=0)
        upgraded = Session.objects.using(connection.alias).get(pk=old_session.pk)
        assert upgraded.revoked_at is not None
        assert upgraded.revoke_reason == "MFA session migration"
    finally:
        unapply_postgresql_schema()


def test_postgres_columns_and_constraints_match_models(migrated_sql):
    """Verify that PostgreSQL columns and constraints match models."""
    connection = migrated_sql
    assert schema_tables(connection) == TABLES
    with connection.cursor() as cursor:
        for app in sorted(APP_LABELS):
            for model in apps.get_app_config(app).get_models():
                meta = model._meta
                cursor.execute(
                    "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attidentity, "
                    "pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute AS a "
                    "LEFT JOIN pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                    "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped",
                    [meta.db_table],
                )
                columns = {
                    column: (sql_type, required, identity, database_default)
                    for column, sql_type, required, identity, database_default in cursor
                }
                fields = [field for field in meta.local_fields if field.concrete]
                assert columns == {
                    field.column: (
                        field.db_type(connection).replace("varchar(", "character varying(", 1),
                        not field.null,
                        "d" if isinstance(field, models.AutoField) else "",
                        str(field.db_default) if field.has_db_default() else None,
                    )
                    for field in fields
                }
                constraints = connection.introspection.get_constraints(cursor, meta.db_table)
                unique_columns = {
                    tuple(constraint["columns"])
                    for constraint in constraints.values() if constraint["unique"]
                }
                foreign_keys = {
                    (tuple(constraint["columns"]), constraint["foreign_key"])
                    for constraint in constraints.values() if constraint["foreign_key"]
                }
                cursor.execute(
                    "SELECT confdeltype FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'f'",
                    [meta.db_table],
                )
                delete_actions = cursor.fetchall()
                assert len(delete_actions) == len(foreign_keys)
                assert all(action in {"a", "r"} for (action,) in delete_actions)  # NO ACTION or RESTRICT
                for field in fields:
                    if field.unique:
                        assert (field.column,) in unique_columns
                    if field.is_relation:
                        target = (field.related_model._meta.db_table, field.target_field.column)
                        assert ((field.column,), target) in foreign_keys
                        assert any(
                            (definition["index"] or definition["unique"])
                            and definition["columns"][:1] == [field.column]
                            for definition in constraints.values()
                        )
                for constraint in meta.constraints:
                    kind = "check" if isinstance(constraint, models.CheckConstraint) else "unique"
                    assert constraints[constraint.name][kind]
                for index in meta.indexes:
                    actual = constraints[index.name]
                    assert actual["index"] and not actual["unique"]
                    assert actual["columns"] == [meta.get_field(field.lstrip("-")).column for field in index.fields]
                    assert actual["orders"] == ["DESC" if field.startswith("-") else "ASC" for field in index.fields]
                pk_fields = meta.pk.fields if isinstance(meta.pk, models.CompositePrimaryKey) else [meta.pk]
                assert [constraint["columns"] for constraint in constraints.values() if constraint["primary_key"]] == [
                    [field.column for field in pk_fields]
                ]

        cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'patient_graph_pending_idx'")
        assert "WHERE (graph_synced_revision < graph_revision)" in cursor.fetchone()[0]
    call_command("check", databases=[connection.alias], verbosity=0)
    call_command("makemigrations", dry_run=True, check=True, verbosity=0)
    migration_plan = StringIO()
    call_command("showmigrations", "--plan", database=connection.alias, stdout=migration_plan)
    applied = migration_plan.getvalue()
    assert applied.index("[X]  identity_tenant.0001_initial") < applied.index("[X]  access_control.0001_initial")
    assert applied.index("[X]  audit.0001_initial") < applied.index("[X]  audit.0002_audit_append_only")


def test_postgres_enforces_registry_and_account_integrity(migrated_sql, registry_patient_factory):
    """Verify that PostgreSQL enforces registry and account integrity."""
    alias = migrated_sql.alias
    patient = registry_patient_factory()
    creator = patient.created_by_user
    registry = Patient.objects.using(alias)
    assert (patient.graph_revision, patient.graph_synced_revision) == (1, 0)
    with pytest.raises(IntegrityError, match="patient_registration_key_unique"), transaction.atomic(using=alias):
        registry_patient_factory(registration_key=patient.registration_key)
    with pytest.raises(IntegrityError, match="patient_graph_revision_valid"), transaction.atomic(using=alias):
        registry.filter(pk=patient.pk).update(graph_synced_revision=2)

    identifier = PatientIdentifier.objects.using(alias)
    identifier.create(patient=patient, id_type="NationalID", id_value="sample-42")
    with pytest.raises(IntegrityError, match="patient_identifier_pair_unique"), transaction.atomic(using=alias):
        identifier.create(patient=patient, id_type="NationalID", id_value="sample-42")
    with pytest.raises(IntegrityError, match="foreign key"), transaction.atomic(using=alias):
        identifier.create(patient_id=patient.pk + 1000, id_type="Passport", id_value="sample-9")

    registry.filter(pk=patient.pk).update(graph_synced_revision=patient.graph_revision)
    accounts = UserAccount.objects.using(alias)
    accounts.create(patient=patient, email="patient@example.invalid", status="Active", password_hash="test-hash")
    with pytest.raises(IntegrityError, match="unique"), transaction.atomic(using=alias):
        accounts.create(patient=patient, email="duplicate@example.invalid", status="Active", password_hash="test-hash")

    role = Role.objects.using(alias).create(name="Doctor")
    UserRole.objects.using(alias).create(user=creator, role=role)
    with pytest.raises(IntegrityError, match="user_role_pkey"), transaction.atomic(using=alias):
        UserRole.objects.using(alias).create(user=creator, role=role)
    with pytest.raises(IntegrityError, match="foreign key"), transaction.atomic(using=alias), migrated_sql.cursor() as cursor:
        cursor.execute("DELETE FROM user_account WHERE user_id = %s", [creator.pk])


def test_postgres_keeps_retry_keys_scoped_and_patient_identity_global(migrated_sql, registry_patient_factory):
    """Verify that PostgreSQL keeps retry keys scoped and patient identity global."""
    alias = migrated_sql.alias
    first = registry_patient_factory()
    other_facility = Tenant.objects.using(alias).create(
        name="Other clinic", tenant_type="Clinic", status="Active",
        session_timeout_min=30, max_failed_attempts=5,
    )
    accounts = UserAccount.objects.using(alias)
    colleague = accounts.create(
        tenant=first.created_by_tenant, email="colleague@example.invalid", status="Active", password_hash="test-hash",
    )
    other_doctor = accounts.create(
        tenant=other_facility, email="other@example.invalid", status="Active", password_hash="test-hash",
    )
    retry_key = first.registration_key
    same_tenant = registry_patient_factory(created_by_user=colleague, registration_key=retry_key)
    other_tenant = registry_patient_factory(
        created_by_tenant=other_facility, created_by_user=other_doctor, registration_key=retry_key,
    )

    assert set(accounts.filter(tenant_id=first.created_by_tenant_id).values_list("pk", flat=True)) == {
        first.created_by_user_id, colleague.pk,
    }
    assert set(Patient.objects.using(alias).filter(
        created_by_tenant_id=first.created_by_tenant_id, registration_key=retry_key,
    ).values_list("pk", flat=True)) == {first.pk, same_tenant.pk}

    with pytest.raises(IntegrityError, match="patient_public_uuid_key"), transaction.atomic(using=alias):
        registry_patient_factory(
            public_uuid=first.public_uuid, created_by_tenant=other_facility, created_by_user=other_doctor,
        )
    identifiers = PatientIdentifier.objects.using(alias)
    identifiers.create(patient=first, id_type="NationalID", id_value="global-id")
    with pytest.raises(IntegrityError, match="patient_identifier_pair_unique"), transaction.atomic(using=alias):
        identifiers.create(patient=other_tenant, id_type="NationalID", id_value="global-id")


def test_postgres_rejects_invalid_policy_and_registry_values(migrated_sql, registry_patient_factory):
    """Verify that PostgreSQL rejects invalid policy and registry values."""
    alias = migrated_sql.alias
    patient = registry_patient_factory()
    tenant = Tenant.objects.using(alias).filter(pk=patient.created_by_tenant_id)
    account = UserAccount.objects.using(alias).filter(pk=patient.created_by_user_id)
    registry = Patient.objects.using(alias).filter(pk=patient.pk)
    cases = [
        (tenant, {"tenant_type": "Unknown"}, "tenant_type_valid"),
        (tenant, {"session_timeout_min": 0}, "tenant_session_timeout_positive"),
        (tenant, {"max_failed_attempts": 0}, "tenant_max_failed_attempts_positive"),
        (account, {"failed_attempts": -1}, "user_account_failed_attempts_nonnegative"),
        (registry, {"graph_revision": 0}, "patient_graph_revision_valid"),
        (registry, {"graph_synced_revision": -1}, "patient_graph_revision_valid"),
    ]
    for records, values, constraint in cases:
        with pytest.raises(IntegrityError, match=constraint), transaction.atomic(using=alias):
            records.update(**values)


@pytest.mark.parametrize("statement", ["UPDATE audit_log_entry SET outcome = 'changed'", "DELETE FROM audit_log_entry", "TRUNCATE audit_log_entry"])
def test_audit_log_rejects_mutations(migrated_sql, statement):
    """Verify that audit log rejects mutations."""
    audit = AuditLogEntry.objects.using(migrated_sql.alias)
    audit.create(action="TEST", entity="test", entity_id="example", outcome="ok", ip_address="127.0.0.1")
    with pytest.raises(IntegrityError, match="audit_log_entry is append-only"), migrated_sql.cursor() as cursor:
        cursor.execute(statement)
    assert audit.get().outcome == "ok"
