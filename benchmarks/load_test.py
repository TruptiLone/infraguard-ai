"""Sustained load test for M10: the full pipeline at a fixed event rate for 30 minutes.

    uv run python benchmarks/load_test.py --rate 2000 --minutes 30 > docs/results/m10-load-test.md

Starts TimescaleDB and secure Kafka (same setup as ``chaos.py``), then runs the services as
processes: 2 ingest consumers, health, correlation and the API. A producer publishes
simulator events at ``--rate`` events/s (simulated time runs faster than the wall clock, so
health judges freshness by data time). A client calls the API 5 times a second.

Every 10 s it records Kafka acknowledgements, rows stored (from the ingest services'
Prometheus counters), the backlog between them, API latency, and each service's CPU and
memory from /proc. Prints a Markdown report; exits 1 if events were lost or the API failed.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

from confluent_kafka import Producer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chaos import RAW, Lab, Supervised, free_port, wait_until, workdir

from infraguard.api.auth import hash_key, new_key
from infraguard.simulator import Simulator, build_leaf_spine

CLK_TCK = os.sysconf("SC_CLK_TCK")


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    return s[min(int(len(s) * q), len(s) - 1)]


def proc_stats(pid: int) -> tuple[float, float] | None:
    """(CPU seconds, RSS MiB) of one process, from /proc."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        cpu = (int(stat[11]) + int(stat[12])) / CLK_TCK
        rss = next(
            int(line.split()[1]) / 1024
            for line in Path(f"/proc/{pid}/status").read_text().splitlines()
            if line.startswith("VmRSS:")
        )
        return cpu, rss
    except (FileNotFoundError, ProcessLookupError, StopIteration):
        return None


def scrape(port: int, name: str) -> float:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3) as r:
            for line in r.read().decode().splitlines():
                if line.startswith(name + " ") or line.startswith(name + "{"):
                    return float(line.rsplit(" ", 1)[1])
    except (urllib.error.URLError, OSError):
        pass
    return float("nan")


@dataclass
class RatePublisher:
    lab: Lab
    rate: float
    seconds: float
    sent: int = 0
    acked: int = 0
    failed: int = 0
    behind_max: float = 0.0  # how far the producer itself fell behind schedule, s
    done: threading.Event = field(default_factory=threading.Event)

    def run(self) -> None:
        p = Producer(
            {
                **self.lab.kafka_client("producer"),
                "enable.idempotence": True,
                "acks": "all",
                "linger.ms": 20,
                "compression.type": "lz4",
            }
        )

        def delivered(err: Any, msg: Any) -> None:
            if err is None:
                self.acked += 1
            else:
                self.failed += 1

        sim = Simulator(build_leaf_spine(), seed=11)
        events = sim.events(10**9)
        started = time.monotonic()
        total = int(self.rate * self.seconds)
        while self.sent < total:
            due = started + self.sent / self.rate
            now = time.monotonic()
            if due > now:
                p.poll(min(due - now, 0.05))
                continue
            self.behind_max = max(self.behind_max, now - due)
            for _ in range(min(200, total - self.sent)):  # publish what is due in small bursts
                e = next(events)
                while True:
                    try:
                        p.produce(
                            RAW,
                            value=e.to_json_bytes(),
                            key=e.to_kafka_key(),
                            on_delivery=delivered,
                        )
                        break
                    except BufferError:
                        p.poll(0.1)
                self.sent += 1
            p.poll(0)
        p.flush(120)
        self.done.set()


@dataclass
class ApiClient:
    port: int
    key: str
    latencies: list[float] = field(default_factory=list)
    codes: dict[int, int] = field(default_factory=dict)
    errors: int = 0
    stop: threading.Event = field(default_factory=threading.Event)

    def run(self) -> None:
        paths = [
            "/api/v1/health",
            "/api/v1/devices?limit=20",
            "/api/v1/devices/leaf-01/metrics?metric=cpu_utilization&limit=100",
        ]
        i = 0
        while not self.stop.wait(0.2):
            path = paths[i % len(paths)]
            i += 1
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}{path}", headers={"X-API-Key": self.key}
            )
            t = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
                    r.read()
                    self.codes[r.status] = self.codes.get(r.status, 0) + 1
            except urllib.error.HTTPError as e:
                self.codes[e.code] = self.codes.get(e.code, 0) + 1
            except OSError:
                self.errors += 1
                continue
            self.latencies.append((time.perf_counter() - t) * 1000)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=2000, help="events per second")
    ap.add_argument("--minutes", type=float, default=30)
    args = ap.parse_args()
    seconds = args.minutes * 60

    with workdir() as work:
        lab = Lab(work)
        key = new_key("loadtest")
        api_port = free_port()
        keys = json.dumps([{"name": "loadtest", "hash": hash_key(key), "scopes": ["read"]}])
        ingest_ports = [free_port(), free_port()]
        services: dict[str, Supervised] = {}
        for i, port in enumerate(ingest_ports):
            services[f"ingest-{i}"] = Supervised(
                f"ingest-{i}",
                [sys.executable, "-m", "infraguard.ingest"],
                lab.env("ingest", INFRAGUARD_METRICS_PORT=str(port)),
                work,
            )
        for name in ("health", "correlation"):
            services[name] = Supervised(
                name,
                [sys.executable, "-m", f"infraguard.{name}"],
                lab.env("ingest", INFRAGUARD_HEALTH_CLOCK="data"),
                work,
            )
        services["api"] = Supervised(
            "api",
            [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "loadtest_app:app",
                "--port",
                str(api_port),
                "--log-level",
                "warning",
            ],
            lab.env(
                "ingest", INFRAGUARD_API_KEYS=keys, PYTHONPATH=str(Path(__file__).resolve().parent)
            ),
            work,
        )
        try:
            wait_until(lambda: _ready(api_port), 120, "API ready")
            pub = RatePublisher(lab, args.rate, seconds)
            client = ApiClient(api_port, key)
            threading.Thread(target=pub.run, daemon=True).start()
            # Query only once the first metrics are stored, so a "device not found" 404
            # before any data exists is not counted as an API failure.
            wait_until(lambda: lab.rows() > 1000, 60, "first rows stored")
            threading.Thread(target=client.run, daemon=True).start()

            samples: list[dict[str, Any]] = []
            t0 = time.monotonic()
            last_cpu: dict[str, float] = {}
            while not pub.done.is_set() or time.monotonic() - t0 < 10:
                time.sleep(10)
                stored = sum(
                    scrape(p, "infraguard_ingest_rows_inserted_total") for p in ingest_ports
                )
                lag = sum(
                    scrape(p, "infraguard_ingest_consumer_lag_messages") for p in ingest_ports
                )
                row: dict[str, Any] = {
                    "t": time.monotonic() - t0,
                    "acked": pub.acked,
                    "stored": stored,
                    "lag": lag,
                }
                for name, svc in services.items():
                    st = proc_stats(svc.proc.pid) if svc.proc else None
                    if st:
                        cpu, rss = st
                        row[f"{name}_cpu"] = (cpu - last_cpu.get(name, cpu)) / 10 * 100
                        row[f"{name}_rss"] = rss
                        last_cpu[name] = cpu
                samples.append(row)
                print(
                    f"{row['t']:.0f}s acked={pub.acked} stored={stored:.0f} lag={lag:.0f}",
                    file=sys.stderr,
                )
            produced_in = time.monotonic() - t0
            drained = wait_until(
                lambda: (
                    sum(scrape(p, "infraguard_ingest_rows_inserted_total") for p in ingest_ports)
                    >= pub.acked
                ),
                600,
                "backlog drained",
            )
            client.stop.set()
            with lab.connect() as c:
                rows = c.execute("SELECT count(*) FROM metrics").fetchone()[0]  # type: ignore[index]
            pg_stats = lab.pg.stats(stream=False)
            kafka_stats = lab.kafka.stats(stream=False)
        finally:
            for svc in services.values():
                svc.stop()
            restarts = {n: s.restarts for n, s in services.items()}
            lab.close()

    steady = [s for s in samples if s["t"] > 60]  # skip the first minute (warm-up)
    backlog = [s["acked"] - s["stored"] for s in steady]
    ok = rows == pub.acked == int(args.rate * seconds) and pub.failed == 0
    api_ok = client.errors == 0 and set(client.codes) <= {200}

    def mem(name: str) -> str:
        vals = [s[f"{name}_rss"] for s in steady if f"{name}_rss" in s]
        return f"{vals[0]:.0f} -> {vals[-1]:.0f} MiB (max {max(vals):.0f})" if vals else "n/a"

    def cpu(name: str) -> str:
        vals = [s[f"{name}_cpu"] for s in steady if f"{name}_cpu" in s]
        return f"{median(vals):.0f}% (p95 {pct(vals, 0.95):.0f}%)" if vals else "n/a"

    print("# M10 load test\n")
    print(
        f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, GitHub run {os.environ.get('GITHUB_RUN_ID', 'local')}, "
        f"{os.cpu_count()} vCPUs, {platform.machine()}. Everything on one machine: Kafka 3.9.1 "
        "(TLS + SCRAM, 6 partitions), TimescaleDB 2.17.2, 2 ingest consumers, health, "
        "correlation, API. Simulator events, 10 devices, simulated time compressed.\n"
    )
    print("| Measure | Value |\n|---|---|")
    for k, v in [
        (
            "Target rate x duration",
            f"{args.rate:,.0f} events/s x {args.minutes:.0f} min = {int(args.rate * seconds):,} events",
        ),
        ("Acknowledged by Kafka / failed", f"{pub.acked:,} / {pub.failed}"),
        ("Rows stored (counted in TimescaleDB)", f"{rows:,}"),
        ("Achieved publish rate", f"{pub.acked / produced_in:,.0f} events/s"),
        ("Producer furthest behind schedule", f"{pub.behind_max:.2f} s"),
        (
            "Backlog after warm-up (acknowledged - stored), median / p99 / max",
            f"{median(backlog):,.0f} / {pct(backlog, 0.99):,.0f} / {max(backlog):,.0f} events",
        ),
        ("Backlog as time at the target rate, p99", f"{pct(backlog, 0.99) / args.rate:.2f} s"),
        ("Producer finished to backlog drained", f"{drained:.1f} s"),
        (
            "API requests (5/s) / errors",
            f"{len(client.latencies):,} / {client.errors} errors, codes {client.codes}",
        ),
        (
            "API latency p50 / p99 / max",
            f"{pct(client.latencies, 0.5):.1f} / {pct(client.latencies, 0.99):.1f} / {max(client.latencies):.0f} ms",
        ),
        ("Ingest CPU per consumer, median", f"{cpu('ingest-0')}, {cpu('ingest-1')}"),
        (
            "Ingest memory per consumer, after warm-up -> end",
            f"{mem('ingest-0')}; {mem('ingest-1')}",
        ),
        ("API memory", mem("api")),
        ("Health / correlation memory", f"{mem('health')}; {mem('correlation')}"),
        (
            "TimescaleDB / Kafka memory at end",
            f"{pg_stats['memory_stats'].get('usage', 0) / 2**20:,.0f} / {kafka_stats['memory_stats'].get('usage', 0) / 2**20:,.0f} MiB",
        ),
        ("Service restarts", ", ".join(f"{n} {r}" for n, r in restarts.items())),
    ]:
        print(f"| {k} | {v} |")
    print("\n| Check | Result |\n|---|---|")
    print(f"| Every acknowledged event stored, none duplicated | {'pass' if ok else '**FAIL**'} |")
    print(f"| Every API request answered 200 | {'pass' if api_ok else '**FAIL**'} |")
    print("\n<details><summary>Samples every 10 s</summary>\n")
    print(
        "| t (s) | acknowledged | stored | backlog | ingest-0 CPU % | ingest-0 MiB |\n|---|---|---|---|---|---|"
    )
    for s in samples:
        print(
            f"| {s['t']:.0f} | {s['acked']:,} | {s['stored']:,.0f} | {s['acked'] - s['stored']:,.0f} | "
            f"{s.get('ingest-0_cpu', float('nan')):.0f} | {s.get('ingest-0_rss', float('nan')):.0f} |"
        )
    print("\n</details>")
    return 0 if ok and api_ok else 1


def _ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/ready", timeout=3) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


if __name__ == "__main__":
    raise SystemExit(main())
