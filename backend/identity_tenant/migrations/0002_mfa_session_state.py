"""Persist the MFA session gate and the last accepted TOTP time step."""

from django.db import migrations, models
from django.utils import timezone


def revoke_unverified_sessions(apps, schema_editor):
    """Revoke any foundation-era bearer sessions that have no MFA state."""
    session = apps.get_model("identity_tenant", "Session")
    session.objects.using(schema_editor.connection.alias).filter(revoked_at__isnull=True).update(
        revoked_at=timezone.now(), revoke_reason="MFA session migration",
    )


class Migration(migrations.Migration):
    """Add the state needed for limited sessions and replay prevention."""

    dependencies = [("identity_tenant", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="mfacredential", name="last_used_step",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="session", name="mfa_pending",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(revoke_unverified_sessions, migrations.RunPython.noop),
    ]
