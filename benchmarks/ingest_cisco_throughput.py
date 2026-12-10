"""Measure the ingest path on real data: Cisco replay -> Kafka -> ingest service -> TimescaleDB.

Prerequisites: `make data`, and the compose stack running WITHOUT the simulator, on an empty
database:

    docker compose down -v
    INFRAGUARD_HEALTH_CLOCK=data docker compose up -d --scale simulator=0
    uv run python benchmarks/ingest_cisco_throughput.py > docs/results/ingest-cisco-copy.md

(`docs/results/m4-ingest-cisco.md` is the earlier run with one INSERT per row.)

Every number in the output is measured by this script on the machine that runs it.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from infraguard.collectors.cisco_ie import CiscoTelemetryReplay
from infraguard.common.kafka import client_config
from infraguard.common.settings import Settings
from infraguard.simulator.__main__ import publish_to_kafka

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/raw/cisco-ie-portflap/portflaptypes.csv.gz"
PROM = "http://localhost:9090/api/v1/query"


def prom(expr: str) -> float | None:
    url = f"{PROM}?{urllib.parse.urlencode({'query': expr})}"
    with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310 (local Prometheus)
        result = json.load(r)["data"]["result"]
    return float(result[0]["value"][1]) if result else None


def main() -> None:
    settings = Settings(kafka_bootstrap_servers="localhost:29092")  # TLS + SCRAM from .env
    password = os.environ.get("INFRAGUARD_DATABASE_PASSWORD", "local-dev-only")
    replay = CiscoTelemetryReplay(DATA)

    t0 = time.perf_counter()
    sent = publish_to_kafka(
        replay.time_ordered_events(), client_config(settings), settings.topic_telemetry_raw
    )
    t_publish = time.perf_counter() - t0

    with psycopg.connect(settings.database_url, password=password, autocommit=True) as conn:
        while True:
            row = conn.execute("SELECT count(*) FROM metrics").fetchone()
            n = row[0] if row else 0
            if n >= sent:
                break
            time.sleep(2)
        t_total = time.perf_counter() - t0
        n_devices = conn.execute("SELECT count(*) FROM devices").fetchone()[0]  # type: ignore[index]

    window = f"{int(t_total) + 60}s"
    q = "histogram_quantile({q}, sum by (le) (increase(infraguard_ingest_batch_seconds_bucket[{w}])))"
    p50 = prom(q.format(q=0.5, w=window))
    p99 = prom(q.format(q=0.99, w=window))
    batches = prom(f"sum(increase(infraguard_ingest_batch_seconds_count[{window}]))")
    peak_lag = prom(f"max_over_time(infraguard_ingest_consumer_lag_messages[{window}])")

    w = sys.stdout.write
    w("# Ingest throughput on the Cisco port-flap data (COPY writes)\n\n")
    w(
        f"Produced by `benchmarks/ingest_cisco_throughput.py` on {datetime.now(UTC):%Y-%m-%d}. "
        f"Machine: {platform.machine()}, {os.cpu_count()} vCPUs. Single Kafka broker, one "
        "ingest worker (batch size 500, COPY into a staging table then one INSERT ... SELECT per batch), TimescaleDB, all in Docker on the "
        "same host.\n\n"
    )
    w("| Measure | Value |\n|---|---:|\n")
    w(f"| Events replayed (event-time order) | {sent:,} |\n")
    w(f"| Devices | {n_devices} |\n")
    w(f"| Publish to Kafka | {t_publish:.1f} s ({sent / t_publish:,.0f} events/s) |\n")
    w(f"| Publish start to last row in TimescaleDB | {t_total:.1f} s |\n")
    w(f"| End-to-end ingest throughput | {sent / t_total:,.0f} events/s |\n")
    if batches:
        w(f"| Batches committed | {batches:,.0f} |\n")
    if p50 is not None and p99 is not None:
        w(
            f"| Batch latency, poll to commit (p50 / p99) | {p50 * 1000:.0f} / {p99 * 1000:.0f} ms |\n"
        )
    if peak_lag is not None:
        w(f"| Peak consumer lag (sampled every 5 s) | {peak_lag:,.0f} messages |\n")
    w("\nBatch percentiles come from the Prometheus histogram, so they are bucket estimates.\n")


if __name__ == "__main__":
    main()
