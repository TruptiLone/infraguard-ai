"""Database access for the correlation service. Writes are idempotent (ADR-003, ADR-014)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from infraguard.correlation.alerts import PROBLEM_STATES, alerts_from_transition
from infraguard.correlation.model import Alert, Incident

_TRANSITIONS = """
SELECT device_id, at, to_state, reasons
FROM device_health_transitions
WHERE at > %(since)s AND at <= %(until)s AND to_state = ANY(%(states)s)
ORDER BY at, device_id
"""

_UPSERT_INCIDENT = """
INSERT INTO incidents (incident_id, state, root_device, first_seen, last_seen, resolved_at,
                       merged_into, devices, alert_count, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
ON CONFLICT (incident_id) DO UPDATE SET
    state = EXCLUDED.state, root_device = EXCLUDED.root_device,
    first_seen = EXCLUDED.first_seen, last_seen = EXCLUDED.last_seen,
    resolved_at = EXCLUDED.resolved_at, merged_into = EXCLUDED.merged_into,
    devices = EXCLUDED.devices, alert_count = EXCLUDED.alert_count, updated_at = now()
WHERE (incidents.state, incidents.root_device, incidents.last_seen, incidents.alert_count,
       incidents.merged_into, incidents.resolved_at)
   IS DISTINCT FROM
      (EXCLUDED.state, EXCLUDED.root_device, EXCLUDED.last_seen, EXCLUDED.alert_count,
       EXCLUDED.merged_into, EXCLUDED.resolved_at)
"""

_INSERT_ALERT = """
INSERT INTO incident_alerts (incident_id, alert_id, device_id, component_id, kind, at, detail)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT DO NOTHING
"""


def load_alerts(conn: psycopg.Connection[Any], since: datetime, until: datetime) -> list[Alert]:
    rows = conn.execute(
        _TRANSITIONS, {"since": since, "until": until, "states": sorted(PROBLEM_STATES)}
    ).fetchall()
    out: list[Alert] = []
    for device_id, at, to_state, reasons in rows:
        out.extend(alerts_from_transition(device_id, at, to_state, list(reasons)))
    return out


def known_ids(conn: psycopg.Connection[Any]) -> set[str]:
    return {r[0] for r in conn.execute("SELECT incident_id FROM incidents").fetchall()}


def save(conn: psycopg.Connection[Any], incidents: Sequence[Incident]) -> int:
    """Upsert incidents and their alerts in one transaction. Returns incidents changed."""
    changed = 0
    with conn.transaction(), conn.cursor() as cur:
        for inc in incidents:
            cur.execute(
                _UPSERT_INCIDENT,
                (
                    inc.incident_id,
                    str(inc.state),
                    inc.root_device,
                    inc.first_seen,
                    inc.last_seen,
                    inc.resolved_at,
                    inc.merged_into,
                    sorted(inc.devices),
                    len(inc.alerts),
                ),
            )
            changed += cur.rowcount
            if inc.merged_into is not None:
                # Its alerts now belong to the incident it was merged into.
                cur.execute(
                    "DELETE FROM incident_alerts WHERE incident_id = %s", (inc.incident_id,)
                )
            cur.executemany(
                _INSERT_ALERT,
                [
                    (
                        inc.incident_id,
                        a.alert_id,
                        a.device_id,
                        a.component_id,
                        a.kind,
                        a.time,
                        a.detail,
                    )
                    for a in inc.alerts
                ],
            )
    return changed


def record_action(
    conn: psycopg.Connection[Any], incident_id: str, actor: str, action: str, detail: dict[str, Any]
) -> None:
    """Append one row to the audit log. Nothing ever updates or deletes these rows."""
    conn.execute(
        "INSERT INTO incident_actions (incident_id, actor, action, detail) VALUES (%s, %s, %s, %s)",
        (incident_id, actor, action, Jsonb(detail)),
    )
