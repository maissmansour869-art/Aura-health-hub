"""Keep foundation tests offline and provision disposable stores for live tests."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from io import StringIO
from uuid import uuid4

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.db.utils import ConnectionHandler

from backend.patient_management.repositories import close_graph_pool, open_graph_driver
from backend.tests.database_environment import isolated_databases


def pytest_addoption(parser):
    """Register the opt-in flag for disposable database tests."""
    parser.addoption(
        "--live-databases", action="store_true", help="Run tests against disposable local databases."
    )


def pytest_collection_modifyitems(config, items):
    """Skip live tests when disposable databases were not requested."""
    if config.getoption("--live-databases"):
        return
    skip = pytest.mark.skip(reason="Use --live-databases to provision disposable databases.")
    for item in items:
        if item.get_closest_marker("live_databases"):
            item.add_marker(skip)


def pytest_configure():
    """Reject any test configuration that could access non-test services."""
    if settings.SETTINGS_MODULE != "backend.aura_health_hub.settings":
        raise pytest.UsageError("Foundation tests must use the project settings.")

    databases = settings.DATABASES
    if (
        set(databases) != {"default"}
        or databases["default"]["ENGINE"] != "django.db.backends.dummy"
        or settings.NEO4J_URI
    ):
        raise pytest.UsageError("Foundation tests require isolated database settings.")


@pytest.fixture(scope="session")
def database_environment(pytestconfig):
    """Start both disposable servers for the opted-in test session."""
    if not pytestconfig.getoption("--live-databases"):
        pytest.skip("Use --live-databases to provision disposable databases.")
    with isolated_databases() as environment:
        try:
            yield environment
        finally:
            close_graph_pool()


@pytest.fixture
def postgresql_connection(database_environment, django_db_blocker, monkeypatch):
    """Expose an isolated PostgreSQL connection and remove its alias afterward."""
    isolated = ConnectionHandler({"default": deepcopy(database_environment.postgresql)})
    alias = "integration"
    with monkeypatch.context() as patch, django_db_blocker.unblock():
        patch.setitem(connections.databases, alias, isolated.databases["default"])
        connection = connections[alias]
        try:
            yield connection
        finally:
            connection.close()
            del connections[alias]


@pytest.fixture
def unapply_postgresql_schema(postgresql_connection):
    """Provide cleanup that rolls every project migration back."""
    def unapply():
        """Reverse all project app migrations on the disposable database."""
        executor = MigrationExecutor(postgresql_connection)
        executor.migrate([(app, None) for app in sorted(executor.loader.migrated_apps)])

    return unapply


@pytest.fixture
def migrated_sql(postgresql_connection, unapply_postgresql_schema):
    """Prepare a clean schema and reverse it when the test completes."""
    try:
        call_command("migrate", database=postgresql_connection.alias, interactive=False, verbosity=0)
        yield postgresql_connection
    finally:
        unapply_postgresql_schema()


@pytest.fixture
def registry_patient_factory(migrated_sql):
    """Create test-only registry patients with valid creator relationships."""
    from backend.identity_tenant.models import Patient, Tenant, UserAccount

    alias = migrated_sql.alias
    clinic = Tenant.objects.using(alias).create(
        name="Test clinic", tenant_type="Clinic", status="Active",
        session_timeout_min=30, max_failed_attempts=5,
    )
    doctor = UserAccount.objects.using(alias).create(
        tenant=clinic, email="doctor@example.invalid", status="Active", password_hash="test-hash",
    )
    defaults = {
        "created_by_tenant": clinic, "created_by_user": doctor, "full_name": "Test Patient",
        "date_of_birth": date(2001, 2, 3), "gender": "test", "phone": "555-0100",
        "registration_request_hash": "a" * 64,
    }

    def create(**overrides):
        """Create the local synthetic test record with supplied overrides."""
        return Patient.objects.using(alias).create(**(defaults | {"registration_key": uuid4()} | overrides))

    return create


@pytest.fixture
def postgresql_transaction(postgresql_connection):
    """Provide a transaction that rolls back all fixture writes."""
    @contextmanager
    def begin():
        """Start a test transaction and roll back when the caller exits."""
        connection = postgresql_connection
        connection.set_autocommit(False)
        try:
            with connection.cursor() as cursor:
                yield cursor
        finally:
            connection.rollback()
            connection.set_autocommit(True)

    return begin


@pytest.fixture
def neo4j_session(database_environment, settings):
    """Open a session using only the disposable Neo4j instance."""
    for name, value in database_environment.neo4j.items():
        setattr(settings, name, value)
    with open_graph_driver() as driver, driver.session(database=settings.NEO4J_DATABASE) as session:
        yield session


@pytest.fixture
def graph_schema(neo4j_session):
    """Initialize the approved graph schema on the disposable server."""
    call_command("init_patient_graph_schema", stdout=StringIO())
    return neo4j_session


@pytest.fixture
def neo4j_transaction(neo4j_session):
    """Provide a graph transaction that rolls back all fixture writes."""
    @contextmanager
    def begin():
        """Start a test transaction and roll back when the caller exits."""
        with neo4j_session.begin_transaction() as active_transaction:
            try:
                yield active_transaction
            finally:
                active_transaction.rollback()

    return begin
