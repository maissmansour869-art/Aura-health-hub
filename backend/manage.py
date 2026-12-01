"""Django management entry point."""

import os
from pathlib import Path
import sys

from django.core.management import execute_from_command_line


def main() -> None:
    """Load local configuration before dispatching a management command."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.aura_health_hub.settings")
    debug = os.environ.get("DJANGO_DEBUG", "true").strip().lower()
    if debug in {"1", "true", "yes", "on"}:
        load_local_environment()
    execute_from_command_line(sys.argv)


def load_local_environment() -> None:
    """Fill unset process variables from the .env file in the project root."""
    env_file = Path(__file__).resolve().parents[1] / ".env"
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return

    for line_number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        name = name.strip()
        if not separator or not name.isascii() or not name.isidentifier():
            raise SystemExit(f"Expected NAME=value in .env on line {line_number}.")
        os.environ.setdefault(name, value.strip())


if __name__ == "__main__":
    main()
