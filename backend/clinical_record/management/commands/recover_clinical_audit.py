"""Retry pending clinical audit writes from an independent process."""

from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from backend.clinical_record.operations import ClinicalOperations
from backend.infrastructure.neo4j import GRAPH_UNAVAILABLE_ERRORS


class Command(BaseCommand):
    help = "Deliver pending clinical audit events once or keep checking them."

    # Set the batch size and the optional watch interval.
    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=100)
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--interval", type=int, default=10)

    # Run the worker without depending on a web request.
    def handle(self, *args, **options):
        batch_size, interval = options["batch_size"], options["interval"]
        if batch_size < 1 or interval < 1:
            raise CommandError("Batch size and interval must be positive.")
        worker = ClinicalOperations(using=settings.AURA_SQL_ALIAS)
        try:
            while True:
                close_old_connections()
                try:
                    delivered, failed = worker.recover_pending(batch_size)
                    self.stdout.write(f"Delivered: {delivered}; waiting for retry: {failed}")
                except GRAPH_UNAVAILABLE_ERRORS as exc:
                    if not options["watch"]:
                        raise CommandError("Clinical storage is unavailable.") from exc
                    self.stderr.write("Clinical storage is unavailable. The worker will retry.")
                if not options["watch"]:
                    return
                sleep(interval)
        except KeyboardInterrupt:
            return
