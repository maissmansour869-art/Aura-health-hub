"""Initialize the configured national patient graph schema."""

from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from backend.patient_management.services import initialize_graph_schema


class Command(BaseCommand):
    """Install and verify the Neo4j schema through Patient Management."""
    help = "Initialize the Sprint 1 patient graph schema in the configured Neo4j database."

    def handle(self, *args, **options):
        """Invoke graph schema initialization and report completion."""
        try:
            initialize_graph_schema()
        except ImproperlyConfigured as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS("Patient graph schema is ready."))
