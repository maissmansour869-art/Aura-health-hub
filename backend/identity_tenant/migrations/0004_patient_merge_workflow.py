"""Add the patient merge and recovery records."""

import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("identity_tenant", "0003_request_quota")]
    operations = [
        migrations.CreateModel(
            name="PatientMerge",
            fields=[
                ("uuid", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("status", models.CharField(max_length=20)),
                ("reason", models.TextField()),
                ("change_manifest_json", models.TextField()),
                ("merged_at", models.DateTimeField(null=True)),
                ("reversed_at", models.DateTimeField(null=True)),
                ("facility_id", models.IntegerField()),
                ("source", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="identity_tenant.patient", to_field="public_uuid")),
                ("target", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="identity_tenant.patient", to_field="public_uuid")),
            ],
            options={"db_table": "patient_merge", "constraints": [
                models.CheckConstraint(condition=~models.Q(source=models.F("target")), name="merge_distinct_identities"),
            ]},
        ),
        migrations.CreateModel(
            name="PatientMergeOperation",
            fields=[
                ("uuid", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("key", models.UUIDField()),
                ("digest", models.CharField(max_length=64)),
                ("action", models.CharField(max_length=12)),
                ("reason", models.TextField()),
                ("ip_address", models.TextField()),
                ("accepted_at", models.DateTimeField()),
                ("result", models.JSONField(null=True)),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="identity_tenant.useraccount")),
                ("merge", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="identity_tenant.patientmerge")),
            ],
            options={"db_table": "patient_merge_operation", "constraints": [
                models.UniqueConstraint(fields=("actor", "key"), name="merge_operation_actor_key_unique"),
            ]},
        ),
    ]
