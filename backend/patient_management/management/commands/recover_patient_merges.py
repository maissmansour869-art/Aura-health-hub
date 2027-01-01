"""Resume patient merges and reversals from their SQL operation records."""

from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections, DatabaseError

from backend.patient_management.merge_services import PatientMergeService


class Command(BaseCommand):
    help = "Retry saved patient merge and reversal operations."

    # Accept an option to keep checking for pending work.
    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")

    # Run a single pass or reuse the same command as a worker.
    def handle(self, *args, **options):
        service = PatientMergeService(using=settings.AURA_SQL_ALIAS)
        try:
            while True:
                close_old_connections()
                try:
                    completed, pending = service.recover_pending()
                    self.stdout.write(f"Completed: {completed}; pending: {pending}")
                except DatabaseError:
                    if not options["watch"]:
                        raise
                    self.stderr.write("The patient registry is unavailable. Retrying.")
                if not options["watch"]:
                    return
                sleep(10)
        except KeyboardInterrupt:
            return
