"""Install the additive clinical graph schema when explicitly requested."""

from django.core.management.base import BaseCommand

from backend.clinical_record.repositories import ClinicalRecordRepository


class Command(BaseCommand):
    help = "Install the Sprint 2 clinical constraints and indexes on the configured Neo4j database."

    # Install only the clinical schema and report completion.
    def handle(self, *args, **options):
        ClinicalRecordRepository().initialize_schema()
        self.stdout.write(self.style.SUCCESS("Clinical graph schema ready."))
