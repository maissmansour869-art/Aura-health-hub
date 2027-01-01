"""List possible orphaned clinical attachments for manual review."""

import json

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from minio.error import MinioException
from neo4j.exceptions import DriverError, Neo4jError
from urllib3.exceptions import HTTPError

from backend.aura_health_hub.errors import ServiceError
from backend.clinical_record.inventory import AttachmentInventoryService


class Command(BaseCommand):
    help = "Preview clinical attachment references without deleting or changing files."

    # Print a report only after the inventory and reference checks finish.
    def handle(self, *args, **options):
        try:
            report = AttachmentInventoryService(using=settings.AURA_SQL_ALIAS).preview()
        except (DatabaseError, DriverError, Neo4jError, MinioException, HTTPError,
                ServiceError, ImproperlyConfigured, OSError, ValueError, TypeError) as exc:
            raise CommandError("Attachment preview incomplete. Keep all objects.") from exc
        self.stdout.write(json.dumps(report, sort_keys=True))
