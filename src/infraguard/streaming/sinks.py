"""Idempotent PostgreSQL writers used from Spark ``foreachBatch``.

Spark may re-run a micro-batch after a failure (the checkpoint records the batch as started
but not committed). Every write here is an upsert keyed on a deterministic ID, so a re-run
batch changes nothing. This is what "exactly-once effects" means in practice (ADR-003).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

import psycopg

_FEATURES_SQL = """
INSERT INTO features (event_time, feature_id, source_event_id, device_id, component_id,
                      metric_name, value, ewma, ewm_std, zscore, flags, feature_version)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (feature_id, event_time) DO NOTHING
"""

# A rollup for a finished window can be re-emitted after a batch retry; last write wins.
_ROLLUP_SQL = """
INSERT INTO metrics_1m (bucket, device_id, component_id, metric_name, samples,
                        avg_value, min_value, max_value)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (device_id, component_id, metric_name, bucket) DO UPDATE SET
    samples = EXCLUDED.samples, avg_value = EXCLUDED.avg_value,
    min_value = EXCLUDED.min_value, max_value = EXCLUDED.max_value
"""


def _chunks(rows: Iterable[tuple[Any, ...]], size: int) -> Iterator[list[tuple[Any, ...]]]:
    chunk: list[tuple[Any, ...]] = []
    for row in rows:
        chunk.append(row)
        if len(chunk) >= size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def write_rows(
    conninfo: str, password: str | None, sql: str, rows: Iterable[tuple[Any, ...]]
) -> int:
    written = 0
    with psycopg.connect(conninfo, password=password, autocommit=True) as conn:
        for chunk in _chunks(rows, 1000):
            with conn.transaction(), conn.cursor() as cur:
                cur.executemany(sql, chunk)
            written += len(chunk)
    return written


def write_features(conninfo: str, password: str | None, rows: Iterable[tuple[Any, ...]]) -> int:
    return write_rows(conninfo, password, _FEATURES_SQL, rows)


def write_rollups(conninfo: str, password: str | None, rows: Iterable[tuple[Any, ...]]) -> int:
    return write_rows(conninfo, password, _ROLLUP_SQL, rows)
