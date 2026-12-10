"""Database access for configuration security (ADR-017). Snapshots and findings are upserts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from infraguard.security.findings import Finding


def latest_snapshot(
    conn: psycopg.Connection[Any], device_id: str
) -> tuple[datetime, str, dict[str, Any]] | None:
    row = conn.execute(
        "SELECT taken_at, config_hash, config FROM config_snapshots WHERE device_id = %s "
        "ORDER BY taken_at DESC LIMIT 1",
        (device_id,),
    ).fetchone()
    return (row[0], row[1], row[2]) if row else None


def snapshot_by_hash(
    conn: psycopg.Connection[Any], device_id: str, config_hash: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT config FROM config_snapshots WHERE device_id = %s AND config_hash = %s "
        "ORDER BY taken_at DESC LIMIT 1",
        (device_id, config_hash),
    ).fetchone()
    return row[0] if row else None


def save_snapshot(
    conn: psycopg.Connection[Any],
    device_id: str,
    at: datetime,
    config_hash: str,
    config: dict[str, Any],
) -> bool:
    """Store a snapshot only if the hash differs from the device's latest. True if stored."""
    latest = latest_snapshot(conn, device_id)
    if latest is not None and latest[1] == config_hash:
        return False
    cur = conn.execute(
        "INSERT INTO config_snapshots (device_id, taken_at, config_hash, config) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (device_id, at, config_hash, Jsonb(config)),
    )
    return cur.rowcount == 1


def baselines(conn: psycopg.Connection[Any]) -> dict[str, str]:
    return dict(conn.execute("SELECT device_id, config_hash FROM config_baselines").fetchall())


def approve(
    conn: psycopg.Connection[Any], device_id: str, config_hash: str, by: str, note: str = ""
) -> None:
    conn.execute(
        "INSERT INTO config_baselines (device_id, config_hash, approved_by, note) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET "
        "config_hash = EXCLUDED.config_hash, approved_by = EXCLUDED.approved_by, "
        "approved_at = now(), note = EXCLUDED.note",
        (device_id, config_hash, by, note),
    )


def collector_status(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT device_id, state, last_update, auth_failures, last_auth_failure, last_error "
        "FROM gnmi_targets"
    )
    cols = [c.name for c in cur.description or ()]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


_UPSERT = """
INSERT INTO security_findings (finding_id, device_id, kind, rule, severity, state, first_seen,
                               last_seen, summary, detail)
VALUES (%s, %s, %s, %s, %s, 'open', %s, %s, %s, %s)
ON CONFLICT (finding_id) DO UPDATE SET
    severity = EXCLUDED.severity, last_seen = EXCLUDED.last_seen,
    summary = EXCLUDED.summary, detail = EXCLUDED.detail, state = 'open', resolved_at = NULL,
    occurrences = security_findings.occurrences
                  + (CASE WHEN security_findings.state = 'resolved' THEN 1 ELSE 0 END)
"""


def sync_findings(
    conn: psycopg.Connection[Any],
    now: datetime,
    evaluated: Mapping[str, Iterable[str]],
    findings: Iterable[Finding],
) -> tuple[int, int]:
    """Open or refresh ``findings``; resolve open ones that were evaluated and not found.

    ``evaluated`` maps a device to the finding kinds that were actually checked this cycle,
    so a device we could not reach keeps its findings instead of having them resolved.
    Returns (open or refreshed, resolved).
    """
    current = list(findings)
    ids = [f.finding_id for f in current]
    resolved = 0
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            _UPSERT,
            [
                (
                    f.finding_id,
                    f.device_id,
                    f.kind,
                    f.rule,
                    f.severity,
                    now,
                    now,
                    f.summary,
                    Jsonb(f.detail),
                )
                for f in current
            ],
        )
        for device, kinds in evaluated.items():
            cur.execute(
                "UPDATE security_findings SET state = 'resolved', resolved_at = %s "
                "WHERE state = 'open' AND device_id = %s AND kind = ANY(%s) "
                "AND NOT (finding_id = ANY(%s))",
                (now, device, sorted(kinds), ids),
            )
            resolved += cur.rowcount
    return len(current), resolved
