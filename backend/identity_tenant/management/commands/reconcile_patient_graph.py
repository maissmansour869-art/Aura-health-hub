"""Resume previously accepted patient graph synchronizations."""

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS

from backend.identity_tenant.services import AccountService


class Command(BaseCommand):
    """Apply pending registry snapshots once without printing patient identifiers."""

    help = "Retry pending PostgreSQL patient registry revisions in Neo4j."

    def add_arguments(self, parser):
        """Accept the configured PostgreSQL database alias."""
        parser.add_argument("--database", default=DEFAULT_DB_ALIAS)

    def handle(self, *args, **options):
        """Run one reconciliation pass and signal any remaining failures."""
        service = AccountService(using=options["database"])
        confirmed, failed = service.reconcile_pending_patients()
        self.stdout.write(f"Confirmed {confirmed} patient graph revision(s).")
        if failed:
            raise CommandError(f"{failed} patient graph revision(s) are still pending.")
