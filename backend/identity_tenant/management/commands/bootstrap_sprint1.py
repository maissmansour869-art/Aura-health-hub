"""Initialize the Sprint 1 roles and optionally the first system administrator."""

from getpass import getpass, GetPassWarning
import warnings

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS

from backend.access_control.services import AccessService
from backend.aura_health_hub.errors import ServiceError
from backend.identity_tenant.services import AccountService


class Command(BaseCommand):
    """Seed roles and read any bootstrap password directly from the terminal."""

    help = "Initialize Sprint 1 roles and optionally create the first system administrator."

    def add_arguments(self, parser):
        """Accept the database alias and the initial administrator's email."""
        parser.add_argument("--database", default=DEFAULT_DB_ALIAS)
        parser.add_argument("--system-admin-email")

    def handle(self, *args, **options):
        """Run the bootstrap service without echoing or logging the password."""
        using = options["database"]
        email = options["system_admin_email"]
        if not email:
            AccessService(using=using).initialize_roles()
            self.stdout.write("Sprint 1 roles initialized.")
            return
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                password = getpass("Initial password: ")
                confirmation = getpass("Confirm initial password: ")
            if password != confirmation:
                raise CommandError("Passwords do not match.")
            AccountService(using=using).bootstrap_system_admin(email, password)
        except (ServiceError, GetPassWarning, EOFError) as exc:
            raise CommandError("Could not provision the initial system administrator.") from exc
        self.stdout.write("Initial system administrator created.")
