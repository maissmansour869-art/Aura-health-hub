"""Add a PostgreSQL-backed request quota shared by application workers."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Create the request quota store used by configured throttles."""

    dependencies = [("identity_tenant", "0002_mfa_session_state")]
    operations = [
        migrations.CreateModel(
            name="RequestQuota",
            fields=[
                ("key", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("window_end", models.BigIntegerField(db_index=True)),
                ("count", models.PositiveIntegerField()),
            ],
            options={"db_table": "request_quota"},
        ),
    ]
