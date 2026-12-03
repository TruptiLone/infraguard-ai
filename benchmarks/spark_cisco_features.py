"""Run the Spark feature job over the Cisco port-flap data and report what it finds.

Prerequisites: `make data`, and Kafka + TimescaleDB from `docker compose up -d kafka
timescaledb kafka-init` with migrations applied (`uv run alembic upgrade head`).

    uv run python benchmarks/spark_cisco_features.py --devices spine2 leaf3 \
        > docs/results/m3-spark-features-cisco.md

Every number in the output is measured by this script on the machine that runs it.
"""

from __future__ import annotations

import argparse
import csv
import os
import platform
import shutil
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from confluent_kafka.admin import AdminClient, NewTopic

from infraguard.collectors.cisco_ie import CiscoTelemetryReplay
from infraguard.common.kafka import client_config, spark_options
from infraguard.common.settings import Settings
from infraguard.simulator.__main__ import publish_to_kafka
from infraguard.streaming.features_job import JobConfig, build_spark, start_queries

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/raw/cisco-ie-portflap/portflaptypes.csv.gz"
LABELS = ROOT / "data/labels/cisco_portflap_events.csv"
Z_ALERT = 4.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--devices", nargs="+", default=["spine2", "leaf3"])
    ap.add_argument("--bootstrap", default="localhost:29092")
    ap.add_argument("--master", default="local[4]")
    ap.add_argument(
        "--file-order",
        action="store_true",
        help="publish in CSV order (grouped by sensor path) to show what the watermark drops",
    )
    args = ap.parse_args()

    # Kafka security (TLS, SCRAM user, CA) comes from .env: see .env.example (admin creates topics).
    settings = Settings(kafka_bootstrap_servers=args.bootstrap)
    password = os.environ.get("INFRAGUARD_DATABASE_PASSWORD", "local-dev-only")
    topic = f"bench-cisco-{uuid.uuid4().hex[:6]}"
    devices = set(args.devices)

    replay = CiscoTelemetryReplay(DATA)
    source = replay.events() if args.file_order else replay.time_ordered_events()
    events = [e for e in source if e.device_id in devices]
    # Compose Kafka has topic auto-creation off, like a production cluster.
    admin = AdminClient(client_config(settings))
    for fut in admin.create_topics([NewTopic(topic, 6, 1)]).values():
        fut.result(30)
    t0 = time.perf_counter()
    publish_to_kafka(events, client_config(settings), topic)
    t_publish = time.perf_counter() - t0

    with psycopg.connect(settings.database_url, password=password, autocommit=True) as conn:
        conn.execute("TRUNCATE features, metrics_1m")

    work = Path(tempfile.mkdtemp(prefix="ig-bench-"))
    spark = build_spark("infraguard-bench", master=args.master)
    spark.sparkContext.setLogLevel("ERROR")
    cfg = JobConfig(
        kafka_bootstrap=settings.kafka_bootstrap_servers,
        topic=topic,
        checkpoint_dir=str(work / "ck"),
        parquet_dir=str(work / "parquet"),
        db_conninfo=settings.database_url,
        db_password=password,
        kafka_options=spark_options(settings),
    )
    t0 = time.perf_counter()
    dropped_by_watermark: dict[str, int] = {}
    for q in start_queries(spark, cfg, available_now=True):
        q.awaitTermination()
        dropped_by_watermark[q.name] = sum(
            op.get("numRowsDroppedByWatermark", 0)
            for p in q.recentProgress
            for op in p.get("stateOperators", [])
        )
    t_spark = time.perf_counter() - t0
    spark.stop()
    shutil.rmtree(work, ignore_errors=True)

    with psycopg.connect(settings.database_url, password=password, autocommit=True) as conn:
        n_features = conn.execute("SELECT count(*) FROM features").fetchone()[0]  # type: ignore[index]
        n_rollups = conn.execute("SELECT count(*) FROM metrics_1m").fetchone()[0]  # type: ignore[index]
        flags = dict(
            conn.execute("SELECT f, count(*) FROM features, unnest(flags) f GROUP BY f").fetchall()
        )
        rows = []
        for lb in csv.DictReader(LABELS.open()):
            if lb["device_id"] not in devices:
                continue
            start = datetime.fromisoformat(lb["start_utc"].replace("Z", "+00:00"))
            first = conn.execute(
                "SELECT min(event_time) FROM features WHERE device_id=%s AND component_id=%s "
                "AND metric_name='interface_in_octets' AND zscore < %s AND event_time >= %s",
                (lb["device_id"], lb["component_id"], -Z_ALERT, start - timedelta(minutes=1)),
            ).fetchone()[0]  # type: ignore[index]
            # Level rule for comparison: rate fell below 10% of the average before this sample.
            first_drop = conn.execute(
                "SELECT min(event_time) FROM ("
                "  SELECT event_time, value,"
                "         lag(ewma) OVER (ORDER BY event_time) AS before"
                "  FROM features WHERE device_id=%s AND component_id=%s"
                "  AND metric_name='interface_in_octets'"
                ") s WHERE before > 0 AND value < 0.1 * before AND event_time >= %s",
                (lb["device_id"], lb["component_id"], start - timedelta(minutes=1)),
            ).fetchone()[0]  # type: ignore[index]
            rows.append((lb, start, first, first_drop))
        alerts = conn.execute(
            "SELECT count(*), count(DISTINCT (device_id, component_id)) FROM features "
            "WHERE metric_name='interface_in_octets' AND abs(zscore) >= %s",
            (Z_ALERT,),
        ).fetchone()
        drop_alerts = conn.execute(
            "SELECT count(*), count(DISTINCT (device_id, component_id)) FROM ("
            "  SELECT device_id, component_id, value,"
            "         lag(ewma) OVER (PARTITION BY device_id, component_id ORDER BY event_time) b"
            "  FROM features WHERE metric_name='interface_in_octets'"
            ") s WHERE b > 0 AND value < 0.1 * b"
        ).fetchone()
        series = conn.execute(
            "SELECT count(DISTINCT (device_id, component_id)) FROM features "
            "WHERE metric_name='interface_in_octets'"
        ).fetchone()[0]  # type: ignore[index]

    w = sys.stdout.write
    w("# M3 results: Spark feature job on the Cisco port-flap data\n\n")
    w(f"Produced by `benchmarks/spark_cisco_features.py` on {datetime.now(UTC):%Y-%m-%d}. ")
    w(
        f"Devices: {', '.join(sorted(devices))}. Machine: {platform.machine()}, {os.cpu_count()} vCPUs, "
    )
    w(
        f"Spark master `{args.master}`, single Kafka broker and TimescaleDB in Docker on the same host.\n\n"
    )
    w("## Volume and timing\n\n| Measure | Value |\n|---|---:|\n")
    w(f"| Events replayed into Kafka | {len(events):,} |\n")
    w(f"| Kafka publish time | {t_publish:.1f} s ({len(events) / t_publish:,.0f} events/s) |\n")
    w(f"| Spark run time, all three queries (incl. JVM start) | {t_spark:.1f} s |\n")
    w(f"| End-to-end Spark throughput | {len(events) / t_spark:,.0f} events/s |\n")
    w(
        f"| Feature rows written | {n_features:,} |\n| 1-minute rollup rows written | {n_rollups:,} |\n"
    )
    w(
        f"| Feature flags | {', '.join(f'{k} {v:,}' for k, v in sorted(flags.items())) or 'none'} |\n"
    )
    w(f"| Publish order | {'CSV file order' if args.file_order else 'event time'} |\n")
    for name, n in sorted(dropped_by_watermark.items()):
        if name != "raw-parquet":
            w(f"| Rows dropped by watermark, `{name}` query | {n:,} |\n")
    w("\n")
    w("This is a batch catch-up run (`availableNow`), not a sustained streaming benchmark.\n\n")
    w("## Labelled events: first alert on the input byte rate\n\n")
    w(
        "| Event | Device / port | Labelled start (UTC) | First z < -4 | Delay | First rate < 10% of EWMA | Delay |\n"
        "|---|---|---|---|---:|---|---:|\n"
    )

    def cell(t: datetime | None, start: datetime) -> str:
        if t is None:
            return "none | no alert"
        return f"{t:%H:%M:%S} | {(t - start).total_seconds():+.0f} s"

    for lb, start, first, first_drop in rows:
        w(
            f"| {lb['event_id']} {lb['kind']} | {lb['device_id']} {lb['component_id']} | {start:%H:%M} "
            f"| {cell(first, start)} | {cell(first_drop, start)} |\n"
        )
    a_rows, a_series = alerts if alerts else (0, 0)
    d_rows, d_series = drop_alerts if drop_alerts else (0, 0)
    w("\n## Alert volume over the whole run (input byte rate, all interfaces)\n\n")
    w("| Rule | Samples flagged | Interfaces flagged |\n|---|---:|---:|\n")
    w(f"| abs(z) >= {Z_ALERT:.0f} | {a_rows:,} | {a_series} of {series} |\n")
    w(f"| rate < 10% of EWMA | {d_rows:,} | {d_series} of {series} |\n\n")
    w("Labels cover 2 interfaces per event (both ends of one link), so any flag elsewhere is ")
    w("unlabelled: a real side effect, normal variability, or noise. This run does not tell ")
    w("them apart.\n")


if __name__ == "__main__":
    main()
