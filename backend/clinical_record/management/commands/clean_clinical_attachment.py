"""Recover one explicitly reviewed orphaned clinical upload."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from minio.error import MinioException
from neo4j.exceptions import DriverError, Neo4jError
from urllib3.exceptions import HTTPError

from backend.aura_health_hub.errors import ServiceError
from backend.clinical_record.upload_recovery import AttachmentRecoveryService


class Command(BaseCommand):
    help = "Check and clean a single reviewed upload after the specified waiting period."

    # Require explicit confirmation for just one reviewed key.
    def add_arguments(self, parser):
        parser.add_argument("--key", required=True)
        parser.add_argument("--min-age-hours", type=int, required=True)
        parser.add_argument("--confirm", action="store_true")

    # Stop on any uncertainty rather than deleting an unverified object.
    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError("Review the key and pass --confirm to proceed.")
        try:
            service = AttachmentRecoveryService(using=settings.AURA_SQL_ALIAS)
            status = service.clean(options["key"], options["min_age_hours"])
        except (DatabaseError, DriverError, Neo4jError, MinioException, HTTPError,
                ServiceError, OSError, ValueError, TypeError, KeyError) as exc:
            raise CommandError("Cleanup incomplete. Review the upload intent before retrying.") from exc
        self.stdout.write(status)
