"""Configure and reuse the Neo4j driver across repository boundaries."""

import atexit
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from neo4j import Driver, GraphDatabase, Session
from neo4j.exceptions import DriverError, TransientError


GRAPH_UNAVAILABLE_ERRORS = (DriverError, TransientError)

_graph_pool_lock = Lock()
_graph_pool = None


# Open a session for the configured Neo4j database.
@contextmanager
def graph_session() -> Iterator[Session]:
    """Open a per-operation session over the configured Neo4j connection pool."""
    database = settings.NEO4J_DATABASE.strip()
    if not database or database.casefold() == "system":
        raise ImproperlyConfigured("NEO4J_DATABASE must name a user database.")
    with _pooled_graph_driver().session(database=database) as session:
        yield session


# Reuse the driver until its settings change.
def _pooled_graph_driver() -> Driver:
    """Reuse Neo4j's thread-safe driver across graph sessions in this process."""
    global _graph_pool
    config = (settings.NEO4J_URI, settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD, settings.NEO4J_REQUIRE_TLS)
    with _graph_pool_lock:
        if _graph_pool is None or _graph_pool[0] != config:
            driver = open_graph_driver()
            if _graph_pool is not None:
                _graph_pool[1].close()
            _graph_pool = (config, driver)
        return _graph_pool[1]


# Open a new Neo4j driver with the configured settings.
def open_graph_driver() -> Driver:
    """Create a Neo4j driver. The caller is responsible for closing it."""
    if not all((settings.NEO4J_URI, settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD)):
        raise ImproperlyConfigured(
            "Neo4j requires NEO4J_URI, NEO4J_USERNAME, and NEO4J_PASSWORD."
        )
    if settings.NEO4J_REQUIRE_TLS and urlsplit(settings.NEO4J_URI).scheme not in {"neo4j+s", "bolt+s"}:
        raise ImproperlyConfigured("Neo4j requires a certificate-verified TLS connection.")

    return GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD),
        connection_timeout=5,
    )


# Close the shared driver when it is no longer needed.
@atexit.register
def close_graph_pool() -> None:
    """Release pooled graph connections when the process or test environment stops."""
    global _graph_pool
    with _graph_pool_lock:
        if _graph_pool is not None:
            _graph_pool[1].close()
            _graph_pool = None
