"""Reads health signals from TimescaleDB and persists health states. All writes idempotent."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import psycopg

from infraguard.health.state import DeviceHealth, HealthConfig, HealthState, Signals

ERROR_METRICS = ("interface_crc_errors", "interface_in_errors")

_DEVICES = "SELECT device_id, last_seen FROM devices"

# An interface "went down" when its latest state in the window is down and it was up at
# some point within the lookback. A port that has been down all along (unused, or shut on
# purpose) does not count: without config data (M8) we cannot tell intent.
_WENT_DOWN = """
WITH latest AS (
    SELECT DISTINCT ON (device_id, component_id) device_id, component_id, value
    FROM metrics
    WHERE metric_name = 'interface_oper_up'
      AND event_time > %(now)s - %(window)s AND event_time <= %(now)s
    ORDER BY device_id, component_id, event_time DESC
)
SELECT l.device_id, l.component_id
FROM latest l
WHERE l.value = 0 AND EXISTS (
    SELECT 1 FROM metrics m
    WHERE m.metric_name = 'interface_oper_up' AND m.value = 1
      AND m.device_id = l.device_id AND m.component_id IS NOT DISTINCT FROM l.component_id
      AND m.event_time > %(now)s - %(lookback)s AND m.event_time <= %(now)s
)
"""

# Error counters: increase over the window, within one boot (a reset is not an error burst).
# Health reads raw metrics only, so it works without the Spark feature job running.
_ERROR_RATES = """
SELECT device_id, component_id, metric_name,
       (array_agg(value ORDER BY event_time DESC))[1]
         - (array_agg(value ORDER BY event_time))[1] AS delta,
       extract(epoch FROM max(event_time) - min(event_time)) AS span_s
FROM metrics
WHERE metric_name = ANY(%(errors)s)
  AND event_time > %(now)s - %(window)s AND event_time <= %(now)s
GROUP BY device_id, component_id, metric_name
HAVING count(DISTINCT boot_id) <= 1
"""

# A reboot shows up as a new boot_id within the window.
_REBOOTED = """
SELECT device_id
FROM metrics
WHERE event_time > %(now)s - %(window)s AND event_time <= %(now)s AND boot_id IS NOT NULL
GROUP BY device_id
HAVING count(DISTINCT boot_id) > 1
"""


def data_clock(conn: psycopg.Connection[Any]) -> datetime | None:
    """The newest event time any device has reported: 'now' for dataset replays."""
    row = conn.execute("SELECT max(last_seen) FROM devices").fetchone()
    return row[0] if row else None


def load_signals(conn: psycopg.Connection[Any], now: datetime, cfg: HealthConfig) -> list[Signals]:
    params = {
        "now": now,
        "window": cfg.window,
        "lookback": cfg.lookback,
        "errors": list(ERROR_METRICS),
    }
    last_seen: dict[str, datetime] = dict(conn.execute(_DEVICES).fetchall())
    down: dict[str, list[str]] = defaultdict(list)
    for device_id, component_id in conn.execute(_WENT_DOWN, params).fetchall():
        down[device_id].append(component_id or "device")
    rates: dict[str, dict[str, float]] = defaultdict(dict)
    for device_id, component_id, metric, delta, span_s in conn.execute(
        _ERROR_RATES, params
    ).fetchall():
        if delta is not None and delta > 0 and span_s:
            key = f"{component_id or 'device'} {metric.removeprefix('interface_')}"
            rates[device_id][key] = float(delta) / float(span_s)
    rebooted = {row[0] for row in conn.execute(_REBOOTED, params).fetchall()}
    return [
        Signals(
            device_id=d,
            last_seen=seen,
            interfaces_went_down=tuple(down.get(d, ())),
            error_rates=rates.get(d, {}),
            rebooted=d in rebooted,
        )
        for d, seen in sorted(last_seen.items())
    ]


def load_health(conn: psycopg.Connection[Any]) -> dict[str, DeviceHealth]:
    rows = conn.execute(
        "SELECT device_id, state, since, reasons, evaluated_at, clean_streak FROM device_health"
    ).fetchall()
    return {
        r[0]: DeviceHealth(r[0], HealthState(r[1]), r[2], tuple(r[3]), r[4], r[5]) for r in rows
    }


_UPSERT = """
INSERT INTO device_health (device_id, state, since, reasons, evaluated_at, clean_streak)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (device_id) DO UPDATE SET
    state = EXCLUDED.state, since = EXCLUDED.since, reasons = EXCLUDED.reasons,
    evaluated_at = EXCLUDED.evaluated_at, clean_streak = EXCLUDED.clean_streak,
    updated_at = now()
"""

_TRANSITION = """
INSERT INTO device_health_transitions (device_id, at, from_state, to_state, reasons)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT DO NOTHING
"""


def save(
    conn: psycopg.Connection[Any],
    updates: Iterable[tuple[DeviceHealth | None, DeviceHealth]],
) -> int:
    """Persist new states in one transaction. Returns the number of transitions recorded."""
    transitions = 0
    with conn.transaction(), conn.cursor() as cur:
        for prev, new in updates:
            cur.execute(
                _UPSERT,
                (
                    new.device_id,
                    new.state.value,
                    new.since,
                    list(new.reasons),
                    new.evaluated_at,
                    new.clean_streak,
                ),
            )
            if prev is None or prev.state is not new.state:
                cur.execute(
                    _TRANSITION,
                    (
                        new.device_id,
                        new.since,
                        prev.state.value if prev else None,
                        new.state.value,
                        list(new.reasons),
                    ),
                )
                transitions += cur.rowcount
    return transitions
