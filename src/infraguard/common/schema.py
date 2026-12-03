"""Is the database at the schema this code expects? (readiness and k8s init containers)

Migrations run once, in their own job. Services must not start work, and the API must not
take traffic, before that job has finished: a service at a newer code version than its
schema fails on its first query, in ways that look like data bugs.
"""

from __future__ import annotations

import argparse
import logging
import time
from typing import Any

import psycopg

log = logging.getLogger(__name__)


def head_revision(ini: str = "alembic.ini") -> str:
    """The newest migration shipped with this code."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(Config(ini)).get_current_head()
    if head is None:
        raise RuntimeError(f"no migrations found via {ini}")
    return head


def current_revision(conn: psycopg.Connection[Any]) -> str | None:
    """The revision the database was migrated to, or None before the first migration."""
    try:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    except psycopg.errors.UndefinedTable:
        conn.rollback()
        return None
    return str(row[0]) if row else None


def wait(timeout_s: float, interval_s: float = 2.0, ini: str = "alembic.ini") -> bool:
    from infraguard.common.db import connect
    from infraguard.common.settings import get_settings

    head = head_revision(ini)
    deadline = time.monotonic() + timeout_s
    current: str | None = None
    while time.monotonic() < deadline:
        try:
            with connect(get_settings()) as conn:
                current = current_revision(conn)
            if current == head:
                return True
        except psycopg.OperationalError as e:
            current = f"unreachable ({e.__class__.__name__})"
        log.info("waiting for schema %s, database is at %s", head, current)
        time.sleep(interval_s)
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.common.schema")
    ap.add_argument("command", choices=["wait"])
    ap.add_argument("--timeout", type=float, default=600)
    args = ap.parse_args(argv)
    logging.basicConfig(level="INFO")
    return 0 if wait(args.timeout) else 1


if __name__ == "__main__":
    raise SystemExit(main())
