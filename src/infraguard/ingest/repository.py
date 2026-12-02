"""Database writes for the ingest service. Every write is idempotent (ADR-003)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import psycopg

from infraguard.schemas import TelemetryEvent

# Rows are first COPYed into a per-session staging table, then moved into the hypertable with
# ONE INSERT ... SELECT. COPY is PostgreSQL's bulk-load protocol: one round trip streams the
# whole batch, instead of one INSERT statement (and one network round trip) per row. The
# staging table keeps ON CONFLICT DO NOTHING, which COPY alone cannot do (ADR-003).
_CREATE_STAGE = """
CREATE TEMP TABLE IF NOT EXISTS metrics_stage (
    event_time timestamptz, event_id text, device_id text, component_id text,
    metric_name text, metric_type text, value double precision, unit text, source text,
    boot_id text, quality_flags text[], schema_version smallint
) ON COMMIT DELETE ROWS
"""
_COPY_STAGE = """
COPY metrics_stage (
    event_time, event_id, device_id, component_id, metric_name, metric_type,
    value, unit, source, boot_id, quality_flags, schema_version
) FROM STDIN
"""
_MOVE_STAGE = """
INSERT INTO metrics (
    event_time, event_id, device_id, component_id, metric_name, metric_type,
    value, unit, source, boot_id, quality_flags, schema_version
)
SELECT
    event_time, event_id, device_id, component_id, metric_name, metric_type,
    value, unit, source, boot_id, quality_flags, schema_version
FROM metrics_stage
ON CONFLICT (event_id, event_time) DO NOTHING
"""

_UPSERT_DEVICE = """
INSERT INTO devices (device_id, site_id, first_seen, last_seen, last_boot_id)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (device_id) DO UPDATE SET
    first_seen   = LEAST(devices.first_seen, EXCLUDED.first_seen),
    last_seen    = GREATEST(devices.last_seen, EXCLUDED.last_seen),
    last_boot_id = CASE WHEN EXCLUDED.last_seen >= devices.last_seen
                        THEN EXCLUDED.last_boot_id ELSE devices.last_boot_id END
"""


def _metric_row(e: TelemetryEvent) -> tuple[Any, ...]:
    return (
        e.event_time,
        e.event_id,
        e.device_id,
        e.component_id,
        e.metric_name,
        e.metric_type.value,
        e.value,
        e.unit,
        e.source,
        e.boot_id,
        sorted(f.value for f in e.quality_flags),
        e.schema_version,
    )


def write_batch(conn: psycopg.Connection[Any], events: Sequence[TelemetryEvent]) -> int:
    """Write events and device heartbeats in ONE transaction. Returns rows newly inserted."""
    if not events:
        return 0
    devices: dict[str, tuple[Any, ...]] = {}
    for e in events:
        prev = devices.get(e.device_id)
        first = min(prev[2], e.event_time) if prev else e.event_time
        last = max(prev[3], e.event_time) if prev else e.event_time
        boot = e.boot_id if (prev is None or e.event_time >= prev[3]) else prev[4]
        devices[e.device_id] = (e.device_id, e.site_id, first, last, boot)

    with conn.transaction(), conn.cursor() as cur:
        cur.execute(_CREATE_STAGE)
        with cur.copy(_COPY_STAGE) as copy:
            for e in events:
                copy.write_row(_metric_row(e))
        cur.execute(_MOVE_STAGE)
        inserted = cur.rowcount
        cur.executemany(_UPSERT_DEVICE, sorted(devices.values()))
    return inserted
