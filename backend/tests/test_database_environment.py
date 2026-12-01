"""Verify DB-03 isolation, authentication, and cleanup with synthetic probes."""

import secrets
import socket
import ssl

import psycopg
import pytest
from django.db import connections
from neo4j import GraphDatabase
from neo4j.exceptions import AuthError

from backend.tests.database_environment import isolated_databases


pytestmark = pytest.mark.live_databases


def test_database_transports_use_tls_12_or_later(database_environment, postgresql_connection, neo4j_session):
    """Check negotiated TLS versions on the real PostgreSQL and Bolt connections."""
    with postgresql_connection.cursor() as cursor:
        cursor.execute("SELECT ssl, version FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
        encrypted, version = cursor.fetchone()
    assert encrypted and version in {"TLSv1.2", "TLSv1.3"}

    assert database_environment.neo4j["NEO4J_URI"].startswith("bolt+s://")
    assert neo4j_session.run("RETURN 1").single(strict=True)[0] == 1
    # Check Bolt's negotiated protocol with the same trust root as the driver.
    with socket.create_connection(("127.0.0.1", database_environment.neo4j_port), timeout=5) as connection:
        with ssl.create_default_context().wrap_socket(connection, server_hostname="127.0.0.1") as tls:
            assert tls.version() in {"TLSv1.2", "TLSv1.3"}


def test_database_transports_reject_mismatched_certificate_names(database_environment):
    """Use the real servers and check that a different hostname fails certificate validation."""
    config = database_environment.postgresql
    with pytest.raises(psycopg.OperationalError, match="does not match host"):
        psycopg.connect(
            host="different.invalid", port=config["PORT"], dbname=config["NAME"],
            user=config["USER"], password=config["PASSWORD"], **config["OPTIONS"],
        )
    with socket.create_connection(("127.0.0.1", database_environment.neo4j_port), timeout=5) as connection:
        with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
            ssl.create_default_context().wrap_socket(connection, server_hostname="different.invalid")


def test_postgresql_requires_authentication(database_environment, postgresql_connection, monkeypatch):
    """Verify that PostgreSQL requires authentication."""
    config = database_environment.postgresql
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    monkeypatch.setenv("POSTGRES_DB", "development")
    assert connections["integration"] is postgresql_connection
    assert connections["default"].settings_dict["ENGINE"] == "django.db.backends.dummy"

    with postgresql_connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), current_user, host(inet_server_addr()), "
            "inet_server_port(), rolsuper, rolcreatedb, rolcreaterole "
            "FROM pg_roles WHERE rolname = current_user"
        )
        assert cursor.fetchone() == (
            config["NAME"], config["USER"], "127.0.0.1", config["PORT"], False, False, False
        )

    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(
            host=config["HOST"],
            port=config["PORT"],
            dbname=config["NAME"],
            user=config["USER"],
            password="intentionally-invalid",
            **config["OPTIONS"],
        )


def test_neo4j_requires_authentication(database_environment, neo4j_session):
    """Verify that Neo4j requires authentication."""
    config = database_environment.neo4j
    user = neo4j_session.run("SHOW CURRENT USER YIELD user RETURN user").single(strict=True)
    assert user["user"] == config["NEO4J_USERNAME"]
    summary = neo4j_session.run("RETURN 1").consume()
    assert summary.database == config["NEO4J_DATABASE"]

    with GraphDatabase.driver(
        config["NEO4J_URI"], auth=(config["NEO4J_USERNAME"], "intentionally-invalid")
    ) as driver, pytest.raises(AuthError):
        driver.verify_connectivity()


def test_postgresql_fixture_rolls_back(postgresql_connection, postgresql_transaction):
    """Verify that PostgreSQL fixture rolls back."""
    with postgresql_transaction() as cursor:
        cursor.execute("CREATE TABLE db03_probe (value integer)")
        cursor.execute("INSERT INTO db03_probe VALUES (1)")
        cursor.execute("SELECT value FROM db03_probe")
        assert cursor.fetchone() == (1,)

    with postgresql_connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('db03_probe')")
        assert cursor.fetchone() == (None,)


def test_neo4j_fixture_rolls_back(neo4j_session, neo4j_transaction):
    """Verify that Neo4j fixture rolls back."""
    with neo4j_transaction() as transaction:
        assert transaction.run("CREATE (probe:Db03Probe) RETURN count(probe)").single()[0] == 1

    assert neo4j_session.run("MATCH (probe:Db03Probe) RETURN count(probe)").single()[0] == 0


def test_cleanup_on_error_only_removes_owned_resources(database_environment, tmp_path, monkeypatch):
    """Verify that cleanup on error only removes owned resources."""
    sibling = tmp_path / "keep.txt"
    sibling.write_text("outside the disposable root")
    # URL-safe generated passwords can start with a dash; the server must still start.
    generate_password = secrets.token_urlsafe
    monkeypatch.setattr(secrets, "token_urlsafe", lambda size: "--" + generate_password(size))

    with pytest.raises(RuntimeError, match="deliberate test failure"):
        with isolated_databases() as second_environment:
            root = second_environment.root
            ports = (second_environment.postgresql["PORT"], second_environment.neo4j_port)
            assert root.is_dir()
            assert root != database_environment.root
            assert database_environment.postgresql["NAME"] != second_environment.postgresql["NAME"]
            raise RuntimeError("deliberate test failure")

    assert not root.exists()
    assert sibling.read_text() == "outside the disposable root"
    for port in ports:
        with socket.socket() as client:
            client.settimeout(1)
            assert client.connect_ex(("127.0.0.1", port)) != 0
    assert database_environment.root.is_dir()
