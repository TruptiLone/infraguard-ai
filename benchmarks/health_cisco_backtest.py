"""Replay the health service over the Cisco port-flap hour and compare with the labels.

Prerequisites: the Cisco data ingested into TimescaleDB (`make up`, then `make replay-cisco`).
The script evaluates fleet health every 10 s of *data* time, as the live service would have
done while the data was being produced, and writes a markdown report to stdout.

    uv run python benchmarks/health_cisco_backtest.py > docs/results/m4-health-cisco.md

It truncates device_health and device_health_transitions first. Every number is measured.
"""

from __future__ import annotations

import csv
import os
import platform
import statistics
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from infraguard.common.settings import Settings
from infraguard.health.service import HealthService
from infraguard.health.state import HealthConfig

ROOT = Path(__file__).resolve().parents[1]
LABELS = ROOT / "data/labels/cisco_portflap_events.csv"
STEP = timedelta(seconds=10)


def main() -> None:
    settings = Settings(_env_file=None)
    password = os.environ.get("INFRAGUARD_DATABASE_PASSWORD", "local-dev-only")
    cfg = HealthConfig()
    with psycopg.connect(settings.database_url, password=password, autocommit=True) as conn:
        conn.execute("TRUNCATE device_health, device_health_transitions")
        row = conn.execute(
            "SELECT min(first_seen), max(last_seen), count(*) FROM devices"
        ).fetchone()
        if row is None or row[0] is None:
            raise SystemExit("no devices: ingest the Cisco data first")
        first, last, n_devices = row
        n_rows = conn.execute("SELECT count(*) FROM metrics").fetchone()[0]  # type: ignore[index]

        clock = [first]
        svc = HealthService(conn, cfg, wall_clock=lambda: clock[0])
        timings: list[float] = []
        t = first + STEP
        while t <= last + STEP:
            clock[0] = t
            started = time.perf_counter()
            svc.evaluate_once()
            timings.append(time.perf_counter() - started)
            t += STEP

        transitions = conn.execute(
            "SELECT device_id, at, from_state, to_state, reasons FROM device_health_transitions "
            "ORDER BY at, device_id"
        ).fetchall()

    labels = list(csv.DictReader(LABELS.open()))
    w = sys.stdout.write
    w("# M4 results: health states on the Cisco port-flap data\n\n")
    w(
        f"Produced by `benchmarks/health_cisco_backtest.py` on {datetime.now(UTC):%Y-%m-%d}. "
        f"Machine: {platform.machine()}, {os.cpu_count()} vCPUs; TimescaleDB in Docker on the "
        f"same host. Data: {n_rows:,} metric rows from {n_devices} devices, "
        f"{first:%H:%M:%S} to {last:%H:%M:%S} UTC on {first:%Y-%m-%d}.\n\n"
    )
    w("Health was evaluated every 10 s of data time with the default rules: heartbeat timeout ")
    w(f"{cfg.heartbeat_timeout.seconds} s, window {cfg.window.seconds} s, lookback ")
    w(f"{cfg.lookback.seconds // 60} min, error threshold {cfg.error_rate_threshold:g}/s, ")
    w(f"{cfg.recovery_evaluations} clean evaluations to recover.\n\n")

    w("## Evaluation cost\n\n| Measure | Value |\n|---|---:|\n")
    w(f"| Evaluations | {len(timings):,} |\n")
    w(f"| Median time per fleet evaluation | {statistics.median(timings) * 1000:.0f} ms |\n")
    p99 = sorted(timings)[int(len(timings) * 0.99) - 1]
    w(f"| p99 time per fleet evaluation | {p99 * 1000:.0f} ms |\n\n")

    w("## Labelled events: first fault_detected transition naming the labelled port\n\n")
    w("| Event | Device / port | Labelled start (UTC) | First fault | Delay vs label |\n")
    w("|---|---|---|---|---:|\n")
    for lb in labels:
        start = datetime.fromisoformat(lb["start_utc"].replace("Z", "+00:00"))
        hit = next(
            (
                at
                for dev, at, _, to, reasons in transitions
                if dev == lb["device_id"]
                and to == "fault_detected"
                and at >= start - timedelta(minutes=2)
                and any(lb["component_id"] in r for r in reasons)
            ),
            None,
        )
        cell = (
            f"{hit:%H:%M:%S} | {(hit - start).total_seconds():+.0f} s"
            if hit
            else "none | not detected"
        )
        w(f"| {lb['event_id']} {lb['kind']} | {lb['device_id']} {lb['component_id']} ")
        w(f"| {start:%H:%M} | {cell} |\n")

    w("\n## All transitions after the first evaluation\n\n")
    later = [x for x in transitions if x[2] is not None]
    by = Counter((x[0], x[3]) for x in later)
    w("| Device | To state | Count |\n|---|---|---:|\n")
    for (dev, to), n in sorted(by.items()):
        w(f"| {dev} | {to} | {n} |\n")
    w("\n<details><summary>Every transition</summary>\n\n")
    w("| Time (UTC) | Device | From | To | Reasons |\n|---|---|---|---|---|\n")
    for dev, at, frm, to, reasons in later:
        w(f"| {at:%H:%M:%S} | {dev} | {frm} | {to} | {'; '.join(reasons)} |\n")
    w("\n</details>\n")


if __name__ == "__main__":
    main()
