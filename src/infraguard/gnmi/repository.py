"""Collector status in the database, so other services (security, API) can see it."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import psycopg

from infraguard.gnmi.collector import TargetStatus

_UPSERT = """
INSERT INTO gnmi_targets (device_id, address, state, last_update, connected_since, attempts,
                          consecutive_failures, auth_failures, last_auth_failure,
                          stale_count, last_error, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
ON CONFLICT (device_id) DO UPDATE SET
    address = EXCLUDED.address, state = EXCLUDED.state, last_update = EXCLUDED.last_update,
    connected_since = EXCLUDED.connected_since, attempts = EXCLUDED.attempts,
    consecutive_failures = EXCLUDED.consecutive_failures,
    auth_failures = EXCLUDED.auth_failures, last_auth_failure = EXCLUDED.last_auth_failure,
    stale_count = EXCLUDED.stale_count,
    last_error = EXCLUDED.last_error, updated_at = now()
"""


def save_status(conn: psycopg.Connection[Any], statuses: Iterable[TargetStatus]) -> None:
    rows = [
        (
            s.device_id,
            s.address,
            str(s.state),
            s.last_update,
            s.connected_since,
            s.attempts,
            s.consecutive_failures,
            s.auth_failures,
            s.last_auth_failure,
            s.stale_count,
            s.last_error,
        )
        for s in statuses
    ]
    if rows:
        with conn.cursor() as cur:
            cur.executemany(_UPSERT, rows)
