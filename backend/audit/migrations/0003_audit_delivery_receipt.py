"""Remember which pending events have reached the audit log."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("audit", "0002_audit_append_only")]
    operations = [
        migrations.CreateModel(
            name="AuditDeliveryReceipt",
            fields=[("event_id", models.UUIDField(primary_key=True, serialize=False))],
            options={"db_table": "audit_delivery_receipt"},
        ),
    ]
