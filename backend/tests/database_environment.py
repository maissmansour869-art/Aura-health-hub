"""Start real database servers in a temporary, test-owned directory."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from typing import Iterator
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from neo4j import GraphDatabase
from neo4j.exceptions import ServiceUnavailable
import psycopg
from psycopg import sql


LOOPBACK = "127.0.0.1"
POSTGRES_OPTIONS = {
    "hostaddr": LOOPBACK,
    "connect_timeout": 5,
    "sslmode": "verify-full",
    "ssl_min_protocol_version": "TLSv1.2",
    "options": "",
}


@dataclass(frozen=True)
class DatabaseEnvironment:
    """Hold connection settings for the two disposable test stores."""
    root: Path
    postgresql: dict = field(repr=False)
    neo4j: dict = field(repr=False)
    neo4j_port: int


def _executable(name, directory):
    """Resolve a required database or Java executable."""
    path = shutil.which(name, path=directory)
    if path is None:
        location = directory or "PATH"
        raise RuntimeError(f"DB-03 requires {name} in {location}.")
    return Path(path).resolve()


def _local_port():
    """Select a free loopback port for a disposable server."""
    with socket.socket() as listener:
        listener.bind((LOOPBACK, 0))
        return listener.getsockname()[1]


def _child_env():
    """Prepare the environment inherited by a test server process."""
    system_vars = {"LANG", "LC_ALL", "PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "WINDIR"}
    return {key: value for key, value in os.environ.items() if key.upper() in system_vars}


def _test_certificate(root):
    """Create a temporary trust root and key for the loopback-only test servers."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "AURA isolated test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(LOOPBACK))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    public = root / "test-ca.crt"
    public.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = root / "test-ca.key"
    private.touch(mode=0o600, exist_ok=False)
    private.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    return public, private


def _run(command, root, env, description, password=None):
    """Run a setup command and report its sanitized failure output."""
    result = subprocess.run(
        command, cwd=root, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=60,
    )
    if result.returncode:
        output = result.stdout.strip()
        if password:
            output = output.replace(password, "<redacted>")
        raise RuntimeError(f"{description} failed:\n{output}")


@contextmanager
def _running_server(command, root, env, log):
    """Run a test server and stop the owned process on exit."""
    with log.open("wb") as output:
        process = subprocess.Popen(
            command, cwd=root, env=env,
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=15)


def _startup_error(database, log):
    """Report server startup failure using the captured test log."""
    output = log.read_text(encoding="utf-8", errors="replace")
    return RuntimeError(f"{database} did not become ready:\n{output[-4000:]}")


def _wait_for_postgresql(process, data, log):
    """Wait for the temporary PostgreSQL instance to accept connections."""
    pidfile = data / "postmaster.pid"
    deadline = monotonic() + 30
    while process.poll() is None and monotonic() < deadline:
        try:
            lines = pidfile.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            lines = []
        # PostgreSQL records the postmaster PID and readiness in the private data directory.
        if len(lines) >= 8 and lines[0] == str(process.pid) and lines[7].strip() == "ready":
            return
        sleep(0.1)
    raise _startup_error("PostgreSQL", log)


@contextmanager
def _postgresql(root, initdb, postgres, certificate, private_key):
    """Initialize a disposable PostgreSQL server with isolated credentials."""
    data = root / "postgresql"
    env = _child_env()
    admin_password = secrets.token_urlsafe(32)
    password_file = root / "postgresql-bootstrap-password"
    password_file.write_text(admin_password + "\n", encoding="ascii")
    try:
        _run(
            [initdb, "-D", data, "--username=postgres", "--auth=scram-sha-256",
             "--encoding=UTF8", "--locale=C", "--no-sync", f"--pwfile={password_file}"],
            root, env, "PostgreSQL cluster initialization",
        )
    finally:
        password_file.unlink(missing_ok=True)

    port = _local_port()
    shutil.copyfile(certificate, data / "server.crt")
    shutil.copy(private_key, data / "server.key")
    hba = data / "pg_hba.conf"
    rules = hba.read_text(encoding="utf-8")
    hba.write_text(
        "".join("hostssl" + line[4:] if line.startswith("host ") else line for line in rules.splitlines(keepends=True)),
        encoding="utf-8",
    )
    with (data / "postgresql.conf").open("a", encoding="ascii") as config:
        config.write(
            f"\nlisten_addresses = '{LOOPBACK}'\nport = {port}\n"
            # The NFR-01 test opens 50 independent API worker connections.
            "unix_socket_directories = ''\nshared_buffers = '32MB'\nmax_connections = 64\n"
            "ssl = on\nssl_min_protocol_version = 'TLSv1.2'\n"
        )

    log = root / "postgresql.log"
    with _running_server([postgres, "-D", data], root, env, log) as process:
        _wait_for_postgresql(process, data, log)
        name = f"aura_test_{secrets.token_hex(8)}"
        password = secrets.token_urlsafe(32)
        client_options = {**POSTGRES_OPTIONS, "sslrootcert": str(certificate)}
        with psycopg.connect(
            host=LOOPBACK, port=port, dbname="postgres", user="postgres", password=admin_password,
            autocommit=True, **client_options,
        ) as admin:
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
                    sql.Identifier(name), sql.Literal(password)
                )
            )
            admin.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(name))
            )
        yield {
            "ENGINE": "django.db.backends.postgresql", "NAME": name, "USER": name,
            "PASSWORD": password, "HOST": LOOPBACK, "PORT": port, "OPTIONS": client_options,
        }


def _wait_for_graph(process, uri, password, database, log):
    """Wait until an authenticated Neo4j query succeeds."""
    deadline = monotonic() + 45
    with GraphDatabase.driver(uri, auth=("neo4j", password), connection_timeout=2) as driver:
        while process.poll() is None and monotonic() < deadline:
            try:
                with driver.session(database=database) as session:
                    session.run("RETURN 1").consume()
                return
            except ServiceUnavailable:
                sleep(0.25)
    raise _startup_error("Neo4j", log)


@contextmanager
def _neo4j(root, java, lib, certificate, private_key):
    """Start Neo4j with isolated configuration and a generated credential."""
    home = root / "neo4j"
    conf = home / "conf"
    conf.mkdir(parents=True)
    port = _local_port()
    database = f"aura-test-{secrets.token_hex(8)}"
    password = secrets.token_urlsafe(32)
    uri = f"bolt+s://{LOOPBACK}:{port}"
    cert_dir = home / "certificates" / "bolt"
    cert_dir.mkdir(parents=True)
    shutil.copyfile(certificate, cert_dir / "public.crt")
    shutil.copy(private_key, cert_dir / "private.key")
    (conf / "neo4j.conf").write_text(
        f"initial.dbms.default_database={database}\n"
        "dbms.security.auth_enabled=true\n"
        "dbms.usage_report.enabled=false\n"
        f"server.default_listen_address={LOOPBACK}\n"
        f"server.bolt.listen_address={LOOPBACK}:{port}\n"
        "server.bolt.tls_level=REQUIRED\n"
        "dbms.ssl.policy.bolt.enabled=true\n"
        "dbms.ssl.policy.bolt.base_directory=certificates/bolt\n"
        "dbms.ssl.policy.bolt.client_auth=NONE\n"
        "dbms.ssl.policy.bolt.tls_versions=TLSv1.2,TLSv1.3\n"
        "server.http.enabled=false\n"
        "server.https.enabled=false\n"
        "server.directories.import=import\n"
        "server.memory.pagecache.size=64m\n",
        encoding="ascii",
    )
    env = {**_child_env(), "NEO4J_HOME": str(home), "NEO4J_CONF": str(conf)}
    command = [java, "-cp", str(lib / "*"), "-Dfile.encoding=UTF-8"]

    # Java expands this file in-process, keeping the password out of process arguments.
    password_args = home / "bootstrap.args"
    password_args.write_text(
        f"org.neo4j.cli.AdminTool dbms set-initial-password -- {password}\n", encoding="ascii"
    )
    try:
        _run(
            [*command, f"@{password_args}"], home, env, "Neo4j initial password setup", password,
        )
    finally:
        password_args.unlink(missing_ok=True)

    log = home / "console.log"
    server_command = [
        *command, "-Xms128m", "-Xmx384m", "org.neo4j.server.Neo4jCommunity",
        f"--home-dir={home}", f"--config-dir={conf}", "--console-mode",
    ]
    with _running_server(server_command, home, env, log) as process:
        _wait_for_graph(process, uri, password, database, log)
        yield {
            "NEO4J_URI": uri, "NEO4J_USERNAME": "neo4j",
            "NEO4J_PASSWORD": password, "NEO4J_DATABASE": database,
            "NEO4J_REQUIRE_TLS": True,
        }, port


@contextmanager
def isolated_databases() -> Iterator[DatabaseEnvironment]:
    """Allocate a fresh server pair. Accept runtime paths only, never endpoint URLs."""
    postgres_bin = os.getenv("AURA_TEST_POSTGRES_BIN")
    initdb = _executable("initdb", postgres_bin)
    postgres = _executable("postgres", postgres_bin)
    java_home = os.getenv("AURA_TEST_JAVA_HOME")
    java = _executable("java", str(Path(java_home) / "bin") if java_home else None)
    neo4j_home = os.getenv("AURA_TEST_NEO4J_HOME")
    if not neo4j_home or not (lib := Path(neo4j_home).resolve() / "lib").is_dir():
        raise RuntimeError("Set AURA_TEST_NEO4J_HOME to the extracted Neo4j Community runtime.")

    with TemporaryDirectory(prefix="aura-db03-") as path:
        root = Path(path).resolve()
        certificate, private_key = _test_certificate(root)
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(certificate)}):
            with _postgresql(root, initdb, postgres, certificate, private_key) as postgresql:
                with _neo4j(root, java, lib, certificate, private_key) as (neo4j, neo4j_port):
                    yield DatabaseEnvironment(root, postgresql, neo4j, neo4j_port)
