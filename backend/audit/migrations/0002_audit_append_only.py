"""Protect audit history against row mutations and bulk truncation."""

from django.db import migrations


class Migration(migrations.Migration):
    """Apply the component's database schema and consistency rules."""
    dependencies = [("audit", "0001_initial")]

    operations = [
        migrations.RunSQL(
            sql=[
                """
                CREATE FUNCTION reject_audit_log_entry_mutation() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'audit_log_entry is append-only' USING ERRCODE = 'check_violation';
                END;
                $$
                """,
                """
                CREATE TRIGGER audit_log_entry_append_only
                BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log_entry
                FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_log_entry_mutation()
                """,
            ],
            reverse_sql=[
                "DROP TRIGGER audit_log_entry_append_only ON audit_log_entry",
                "DROP FUNCTION reject_audit_log_entry_mutation()",
            ],
        ),
    ]
