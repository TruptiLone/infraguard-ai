"""Failure experiments for M10: break one thing at a time while telemetry flows, then check
that nothing was lost or duplicated and measure how long recovery took.

    uv run python benchmarks/chaos.py > docs/results/m10-chaos.md

Each experiment starts fresh containers: TimescaleDB, and Kafka with TLS, SCRAM users and
ACLs (the same broker script as compose and Kubernetes). Services run as real processes
(``python -m infraguard.ingest``) under a small supervisor that restarts them when they exit,
as Kubernetes would. A producer publishes simulator events at a fixed rate as the
``producer`` user. Needs Docker; the Spark experiment also needs Java 17+.

Exits 1 if any invariant fails (an event lost, a row duplicated, a feature changed).
"""

from __future__ import annotations

import argparse
import contextlib
import os
import platform
import random
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import docker
import psycopg
from confluent_kafka import Producer

from infraguard.common.devcerts import issue, write
from infraguard.simulator import Simulator, build_leaf_spine

ROOT = Path(__file__).resolve().parents[1]
PASSWORDS = {"admin": "adm1n", "producer": "pr0ducer", "ingest": "1ngest", "spark": "sp4rk"}
DB_PASSWORD = "chaos"  # noqa: S105 - throwaway container
RAW = "fleet.telemetry.raw"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_until(cond: Callable[[], bool], timeout: float, what: str, step: float = 0.5) -> float:
    started = time.monotonic()
    while not cond():
        if time.monotonic() - started > timeout:
            raise TimeoutError(f"{what} not reached in {timeout:.0f} s")
        time.sleep(step)
    return time.monotonic() - started


# -- infrastructure --------------------------------------------------------------------------


class Lab:
    """Fresh TimescaleDB + secure Kafka with fixed host ports, so they survive kill/start."""

    def __init__(self, work: Path) -> None:
        self.docker = docker.from_env()
        self.work = work
        certs = work / "certs"
        write(certs, issue(["localhost", "kafka"]))
        os.chmod(certs, 0o755)  # noqa: S103 - the broker runs as uid 1000
        self.ca = certs / "ca.pem"
        self.kafka_port, self.pg_port = free_port(), free_port()
        env = {f"KAFKA_PASSWORD_{u.upper()}": p for u, p in PASSWORDS.items()}
        self.kafka = self.docker.containers.run(
            "apache/kafka:3.9.1",
            entrypoint=["sh", "/deploy/start.sh"],
            environment={
                **env,
                "KAFKA_ADVERTISED": "localhost:9092",
                "KAFKA_EXTERNAL_ADVERTISED": f"localhost:{self.kafka_port}",
                "KAFKA_USERS": " ".join(PASSWORDS),
            },
            volumes={
                str(ROOT / "deploy/k8s/base/kafka"): {"bind": "/deploy", "mode": "ro"},
                str(certs): {"bind": "/etc/kafka/certs", "mode": "ro"},
            },
            ports={"29092/tcp": self.kafka_port},
            detach=True,
        )
        self.pg = self.docker.containers.run(
            "timescale/timescaledb:2.17.2-pg16",
            environment={
                "POSTGRES_USER": "infraguard",
                "POSTGRES_DB": "infraguard",
                "POSTGRES_PASSWORD": DB_PASSWORD,
            },
            ports={"5432/tcp": self.pg_port},
            detach=True,
        )
        self.wait_db()
        self.wait_kafka()
        code, out = self.kafka.exec_run(
            ["sh", "/deploy/init.sh"],
            environment={
                "KAFKA_BOOTSTRAP": "localhost:9092",
                "KAFKA_PASSWORD_ADMIN": PASSWORDS["admin"],
                "KAFKA_CA": "/etc/kafka/certs/ca.pem",
            },
        )
        if code != 0:
            raise RuntimeError(out.decode())
        self.migrate()

    @property
    def db_url(self) -> str:
        return f"postgresql://infraguard@localhost:{self.pg_port}/infraguard"

    def connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(
            self.db_url, password=DB_PASSWORD, autocommit=True, connect_timeout=3
        )

    def db_up(self) -> bool:
        try:
            with self.connect() as c:
                c.execute("SELECT 1")
            return True
        except psycopg.OperationalError:
            return False

    def wait_db(self) -> float:
        # The image restarts postgres once after init; require a few good checks in a row.
        ok = [0]

        def stable() -> bool:
            ok[0] = ok[0] + 1 if self.db_up() else 0
            return ok[0] >= 3

        return wait_until(stable, 120, "database ready")

    def wait_kafka(self) -> float:
        def started() -> bool:
            self.kafka.reload()
            return b"Kafka Server started" in self.kafka.logs(tail=200)

        return wait_until(started, 120, "kafka started")

    def migrate(self) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT,
            env={**os.environ, **self.env("admin")},
            check=True,
            capture_output=True,
        )

    def env(self, kafka_user: str, **extra: str) -> dict[str, str]:
        return {
            "INFRAGUARD_DATABASE_URL": self.db_url,
            "INFRAGUARD_DATABASE_PASSWORD": DB_PASSWORD,
            "INFRAGUARD_KAFKA_BOOTSTRAP_SERVERS": f"localhost:{self.kafka_port}",
            "INFRAGUARD_KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
            "INFRAGUARD_KAFKA_USERNAME": kafka_user,
            "INFRAGUARD_KAFKA_PASSWORD": PASSWORDS[kafka_user],
            "INFRAGUARD_KAFKA_CA_FILE": str(self.ca),
            "INFRAGUARD_LOG_LEVEL": "INFO",
            "PYTHONUNBUFFERED": "1",  # a SIGKILL must not swallow buffered log lines
            "INFRAGUARD_METRICS_PORT": str(free_port()),
            **extra,
        }

    def kafka_client(self, user: str) -> dict[str, str]:
        return {
            "bootstrap.servers": f"localhost:{self.kafka_port}",
            "security.protocol": "SASL_SSL",
            "sasl.mechanism": "SCRAM-SHA-512",
            "sasl.username": user,
            "sasl.password": PASSWORDS[user],
            "ssl.ca.location": str(self.ca),
        }

    def rows(self, table: str = "metrics") -> int:
        try:
            with self.connect() as c:
                row = c.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
                return int(row[0]) if row else 0
        except psycopg.OperationalError:
            return -1

    def close(self) -> None:
        for c in (self.kafka, self.pg):
            with contextlib.suppress(Exception):
                c.remove(force=True)


# -- processes -------------------------------------------------------------------------------


class Supervised:
    """Run a service as a process and restart it 1 s after it exits, like restartPolicy."""

    def __init__(self, name: str, args: list[str], env: dict[str, str], log_dir: Path) -> None:
        self.name, self.args, self.env = name, args, {**os.environ, **env}
        self.log = log_dir / f"{name}.log"
        self.proc: subprocess.Popen[bytes] | None = None
        self.exits: list[tuple[float, int]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        with self.log.open("ab") as out:
            while not self._stop.is_set():
                self.proc = subprocess.Popen(  # noqa: S603
                    self.args,
                    cwd=ROOT,
                    env=self.env,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,  # own process group: kills reach the JVM too
                )
                code = self.proc.wait()
                if self._stop.is_set():
                    return
                self.exits.append((time.monotonic(), code))
                self._stop.wait(1.0)

    @property
    def restarts(self) -> int:
        return len(self.exits)

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            # The whole group: for Spark, the Python driver and the JVM it started.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)

    def stop(self) -> None:
        self._stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.proc:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)  # leftovers such as a JVM
        self._thread.join(25)


@dataclass
class Publisher:
    """Publish simulator events at a steady rate; count what Kafka acknowledged."""

    lab: Lab
    events: list[Any]
    rate: float
    sent: int = 0
    acked: int = 0
    failed: int = 0
    done: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> Publisher:
        self._thread.start()
        return self

    def _on_delivery(self, err: Any, msg: Any) -> None:
        if err is None:
            self.acked += 1
        else:
            self.failed += 1

    def _run(self) -> None:
        p = Producer(
            {
                **self.lab.kafka_client("producer"),
                "enable.idempotence": True,
                "acks": "all",
                "linger.ms": 20,
            }
        )
        started = time.monotonic()
        for i, e in enumerate(self.events):
            due = started + i / self.rate
            while (delay := due - time.monotonic()) > 0:
                p.poll(min(delay, 0.05))
            while True:
                try:
                    p.produce(
                        RAW,
                        value=e.to_json_bytes(),
                        key=e.to_kafka_key(),
                        on_delivery=self._on_delivery,
                    )
                    break
                except BufferError:
                    p.poll(0.2)
            self.sent += 1
            p.poll(0)
        p.flush(300)
        self.done.set()

    def wait(self, timeout: float = 600) -> None:
        if not self.done.wait(timeout):
            raise TimeoutError("publisher did not finish")


def sim_events(n_steps: int, seed: int) -> list[Any]:
    start = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=seed)
    return list(Simulator(build_leaf_spine(), seed=seed, start=start).events(n_steps))


@dataclass
class Result:
    name: str
    fault: str
    checks: list[tuple[str, bool, str]]
    measures: list[tuple[str, str]]

    @property
    def passed(self) -> bool:
        return all(ok for _, ok, _ in self.checks)


class Backlog:
    """Sample (acknowledged - stored) every 0.5 s: how far storage fell behind Kafka."""

    def __init__(self, lab: Lab, pub: Publisher) -> None:
        self.lab, self.pub, self.max = lab, pub, 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        while not self._stop.wait(0.5):
            rows = self.lab.rows()
            if rows >= 0:
                self.max = max(self.max, self.pub.acked - rows)

    def stop(self) -> None:
        self._stop.set()
        self._t.join(5)


def ingest(lab: Lab, work: Path, n: int = 1) -> list[Supervised]:
    return [
        Supervised(
            f"ingest-{i}", [sys.executable, "-m", "infraguard.ingest"], lab.env("ingest"), work
        )
        for i in range(n)
    ]


def caught_up_after(
    lab: Lab, pub: Publisher, since: float, target: int, timeout: float = 300
) -> float:
    wait_until(lambda: lab.rows() >= target, timeout, f"{target} rows stored")
    return time.monotonic() - since


def common_checks(lab: Lab, pub: Publisher, expected: int) -> list[tuple[str, bool, str]]:
    with lab.connect() as c:
        rows, distinct = c.execute(
            "SELECT count(*), count(DISTINCT event_id) FROM metrics"
        ).fetchone()  # type: ignore[misc]
    return [
        (
            "Kafka acknowledged every event",
            pub.acked == expected and pub.failed == 0,
            f"{pub.acked:,} of {expected:,} acknowledged, {pub.failed} failed",
        ),
        ("No event lost", rows == expected, f"{rows:,} rows stored for {expected:,} events"),
        ("No duplicate row", rows == distinct, f"{rows - distinct} duplicates"),
    ]


# -- experiments -----------------------------------------------------------------------------


def broker_kill(work: Path, outage: float) -> Result:
    lab = Lab(work)
    svc = ingest(lab, work)
    try:
        events = sim_events(120, seed=1)  # 10,560 events
        pub = Publisher(lab, events, rate=100).start()
        backlog = Backlog(lab, pub)
        time.sleep(25)
        lab.kafka.kill()
        killed = time.monotonic()
        time.sleep(outage)
        lab.kafka.start()
        lab.wait_kafka()
        back = time.monotonic()
        resumed = caught_up_after(lab, pub, back, pub.sent)
        pub.wait()
        wait_until(lambda: lab.rows() >= len(events), 300, "all rows stored")
        backlog.stop()
        return Result(
            "Kafka broker killed",
            f"`docker kill` the only broker, restart after {outage:.0f} s",
            common_checks(lab, pub, len(events)),
            [
                ("Broker down (kill to 'Kafka Server started')", f"{back - killed:.1f} s"),
                ("Broker back to every event produced so far stored", f"{resumed:.1f} s"),
                ("Largest backlog (acknowledged, not yet stored)", f"{backlog.max:,} events"),
                ("Ingest process restarts", str(svc[0].restarts)),
            ],
        )
    finally:
        for s in svc:
            s.stop()
        lab.close()


def db_outage(work: Path, outage: float) -> Result:
    lab = Lab(work)
    svc = ingest(lab, work)
    try:
        events = sim_events(120, seed=2)
        pub = Publisher(lab, events, rate=100).start()
        backlog = Backlog(lab, pub)
        time.sleep(25)
        lab.pg.stop(timeout=10)
        stopped = time.monotonic()
        time.sleep(outage)
        lab.pg.start()
        lab.wait_db()
        back = time.monotonic()
        resumed = caught_up_after(lab, pub, back, pub.sent)
        pub.wait()
        wait_until(lambda: lab.rows() >= len(events), 300, "all rows stored")
        backlog.stop()
        return Result(
            "Database down",
            f"stop TimescaleDB (clean shutdown), start it after {outage:.0f} s",
            common_checks(lab, pub, len(events)),
            [
                ("Database unavailable", f"{back - stopped:.1f} s"),
                ("Database back to every event produced so far stored", f"{resumed:.1f} s"),
                ("Largest backlog (acknowledged, not yet stored)", f"{backlog.max:,} events"),
                (
                    "Ingest process restarts (crash on lost connection, then retry)",
                    str(svc[0].restarts),
                ),
            ],
        )
    finally:
        for s in svc:
            s.stop()
        lab.close()


def consumer_kills(work: Path, kills: int, seed: int = 7) -> Result:
    lab = Lab(work)
    svc = ingest(lab, work, n=2)
    rng = random.Random(seed)  # noqa: S311 - choosing kill times, not secrets
    try:
        events = sim_events(120, seed=3)
        pub = Publisher(lab, events, rate=120).start()
        time.sleep(15)
        done = 0
        while done < kills and not pub.done.is_set():
            time.sleep(rng.uniform(2, 6))
            rng.choice(svc).kill()
            done += 1
        pub.wait()
        settle = time.monotonic()
        wait_until(lambda: lab.rows() >= len(events), 300, "all rows stored")
        return Result(
            "Consumers killed mid-stream",
            f"`SIGKILL` one of 2 ingest processes {done} times at random points (2-6 s apart)",
            common_checks(lab, pub, len(events)),
            [
                ("Kills", str(done)),
                ("Process restarts", str(sum(s.restarts for s in svc))),
                ("Producer finished to all rows stored", f"{time.monotonic() - settle:.1f} s"),
            ],
        )
    finally:
        for s in svc:
            s.stop()
        lab.close()


def wait_settled(lab: Lab, table: str, what: str) -> None:
    """Wait until the row count is non-zero and unchanged for 30 s."""
    stable = [0, -1]

    def settled() -> bool:
        n = lab.rows(table)
        stable[0] = stable[0] + 1 if n == stable[1] and n > 0 else 0
        stable[1] = n
        return stable[0] >= 6

    wait_until(settled, 900, f"{what} run settled", step=5)


def features(lab: Lab) -> set[tuple[Any, ...]]:
    with lab.connect() as c:
        rows = c.execute(
            "SELECT feature_id, event_time, round(value::numeric, 6), round(ewma::numeric, 6) "
            "FROM features"
        ).fetchall()
    return set(rows)


def spark_kill(work: Path) -> Result:
    """Same events twice: once undisturbed, once with the job SIGKILLed mid-stream."""
    lab = Lab(work)
    try:
        events = sim_events(60, seed=4)  # 5,280 events
        pub = Publisher(lab, events, rate=200).start()
        pub.wait()
        runs: dict[str, set[tuple[Any, ...]]] = {}
        measures: list[tuple[str, str]] = []
        for mode in ("clean", "killed"):
            with lab.connect() as c:
                c.execute("TRUNCATE features, metrics_1m")
            ck = work / f"spark-{mode}"
            env = lab.env(
                "spark",
                INFRAGUARD_CHECKPOINT_DIR=str(ck / "checkpoints"),
                INFRAGUARD_PARQUET_DIR=str(ck / "parquet"),
                SPARK_MASTER="local[2]",
            )
            job = Supervised(
                f"spark-{mode}", [sys.executable, "-m", "infraguard.streaming"], env, work
            )
            try:
                if mode == "killed":
                    wait_until(lambda: lab.rows("features") > 0, 600, "first features")
                    first = lab.rows("features")
                    job.kill()
                    killed = time.monotonic()
                    wait_until(
                        lambda n=first: lab.rows("features") > n, 600, "features after restart"
                    )
                    measures.append(
                        (
                            "Kill to new features written (restart incl. JVM start)",
                            f"{time.monotonic() - killed:.0f} s",
                        )
                    )
                    measures.append(("Feature rows written before the kill", f"{first:,}"))
                wait_settled(lab, "features", mode)
                runs[mode] = features(lab)
            finally:
                job.stop()
        clean, killed_rows = runs["clean"], runs["killed"]
        measures.insert(0, ("Feature rows, undisturbed run", f"{len(clean):,}"))
        return Result(
            "Spark job killed",
            "`SIGKILL` the Spark feature job after its first batch, restart on the same checkpoint",
            [
                (
                    "Same feature rows as the undisturbed run",
                    clean == killed_rows,
                    f"{len(killed_rows):,} vs {len(clean):,}; {len(clean - killed_rows)} missing, {len(killed_rows - clean)} different",
                ),
            ],
            measures,
        )
    finally:
        lab.close()


EXPERIMENTS: dict[str, Callable[[Path, argparse.Namespace], Result]] = {
    "broker": lambda w, a: broker_kill(w, a.outage),
    "database": lambda w, a: db_outage(w, a.outage),
    "consumer": lambda w, a: consumer_kills(w, a.kills),
    "spark": lambda w, a: spark_kill(w),
}


@contextlib.contextmanager
def workdir() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="ig-chaos-") as d:
        yield Path(d)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", choices=sorted(EXPERIMENTS), default=list(EXPERIMENTS))
    ap.add_argument("--outage", type=float, default=20, help="seconds the broker/database is down")
    ap.add_argument("--kills", type=int, default=10)
    args = ap.parse_args()
    results = []
    for name in args.only:
        print(f"running {name}...", file=sys.stderr)
        with workdir() as w:
            try:
                results.append(EXPERIMENTS[name](w, args))
            except Exception as e:  # report and carry on with the other experiments
                for log in sorted(w.glob("*.log")):
                    print(
                        f"--- {log.name}\n{log.read_text(errors='replace')[-3000:]}",
                        file=sys.stderr,
                    )
                results.append(
                    Result(name, "harness error", [("Experiment ran", False, repr(e)[:300])], [])
                )

    print("# M10 failure experiments\n")
    print(
        f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, GitHub run {os.environ.get('GITHUB_RUN_ID', 'local')}, "
        f"{os.cpu_count()} vCPUs, {platform.machine()}. Kafka 3.9.1 (TLS + SCRAM + ACLs), "
        "TimescaleDB 2.17.2, simulator events (88 per 10 s step, 10 devices).\n"
    )
    for r in results:
        print(f"## {r.name}: {'pass' if r.passed else 'FAIL'}\n\nFault: {r.fault}.\n")
        print("| Check | Result | Detail |\n|---|---|---|")
        for name, ok, detail in r.checks:
            print(f"| {name} | {'pass' if ok else '**FAIL**'} | {detail} |")
        if r.measures:
            print("\n| Measure | Value |\n|---|---|")
            for k, v in r.measures:
                print(f"| {k} | {v} |")
        print()
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
