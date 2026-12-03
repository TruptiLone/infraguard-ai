"""gNMI command line.

python -m infraguard.gnmi collect             # stream from every target into Kafka
python -m infraguard.gnmi collect --stdout    # print events instead (no Kafka, no DB)
python -m infraguard.gnmi lab --out lab/targets.local.json   # run lab devices locally
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
from pathlib import Path
from typing import Any

from infraguard.common.heartbeat import beat
from infraguard.common.kafka import client_config
from infraguard.common.logging import configure_logging
from infraguard.common.settings import get_settings
from infraguard.gnmi.collector import Session, SessionConfig, Sink, TargetStatus
from infraguard.gnmi.target import load_targets
from infraguard.schemas import TelemetryEvent

log = logging.getLogger(__name__)


class KafkaSink:
    def __init__(self, kafka: dict[str, str], topic: str) -> None:
        from confluent_kafka import Producer

        self.topic = topic
        self.producer = Producer(
            {
                **kafka,
                "enable.idempotence": True,
                "acks": "all",
                "linger.ms": 20,
            }
        )

    def __call__(self, events: list[TelemetryEvent]) -> None:
        for e in events:
            while True:
                try:
                    self.producer.produce(self.topic, value=e.to_json_bytes(), key=e.to_kafka_key())
                    break
                except BufferError:  # local queue full: wait for Kafka instead of dropping
                    self.producer.poll(0.5)
        self.producer.poll(0)

    def close(self) -> None:
        self.producer.flush(30)


def _stdout_sink(events: list[TelemetryEvent]) -> None:
    for e in events:
        sys.stdout.write(e.model_dump_json() + "\n")


async def collect(stdout: bool) -> int:
    settings = get_settings()
    targets = load_targets(Path(settings.gnmi_targets_path))
    cfg = SessionConfig(
        sample_interval=settings.gnmi_sample_interval_s,
        stale_after=settings.gnmi_stale_after_s,
    )
    kafka: KafkaSink | None = None
    sink: Sink
    if stdout:
        sink = _stdout_sink
    else:
        kafka = KafkaSink(client_config(settings), settings.topic_telemetry_raw)
        sink = kafka
    sessions = [Session(t, sink, cfg) for t in targets]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    async def flush_status() -> None:
        """Write every session's status to the database periodically (not per response)."""
        from infraguard.common.db import connect
        from infraguard.gnmi.repository import save_status

        with connect(settings) as conn:
            while not stop.is_set():
                statuses: list[TargetStatus] = [s.status for s in sessions]
                try:
                    await asyncio.to_thread(save_status, conn, statuses)
                except Exception:  # the collector keeps streaming if the DB is away
                    log.exception("could not save collector status")
                beat()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), settings.gnmi_status_flush_s)
            await asyncio.to_thread(save_status, conn, [s.status for s in sessions])

    log.info("collecting from %d targets", len(targets))
    tasks = [asyncio.create_task(s.run()) for s in sessions]
    if not stdout:
        tasks.append(asyncio.create_task(flush_status()))
    await stop.wait()
    for s in sessions:
        s.stop()
    await asyncio.wait(tasks, timeout=15)
    if kafka is not None:
        kafka.close()
    return 0


async def lab(
    out: Path, base_port: int, host: str, password: str, count: int, interfaces: int
) -> int:
    """Run lab devices: the simulator topology's spines and leaves, or ``count`` synthetic."""
    from infraguard.gnmi.labdevice import LabDevice, serve
    from infraguard.simulator import build_leaf_spine

    topo = build_leaf_spine()
    site = topo.devices[0].site_id
    if count:
        names = [
            (f"lab-{i:03d}", [f"Ethernet{j}" for j in range(1, interfaces + 1)])
            for i in range(1, count + 1)
        ]
    else:
        names = [
            (d.device_id, list(d.interfaces))
            for d in topo.devices
            if str(d.role) in ("spine", "leaf")
        ]
    servers = []
    targets: list[dict[str, Any]] = []
    for i, (device_id, intfs) in enumerate(names):
        dev = LabDevice(device_id, intfs, password=password, seed=i)
        server, port = await serve(dev, base_port + i, host="0.0.0.0")  # noqa: S104 - lab
        servers.append(server)
        targets.append({"device_id": device_id, "address": f"{host}:{port}"})
    out.write_text(
        json.dumps(
            {
                "defaults": {
                    "username": "admin",
                    "password_env": "INFRAGUARD_GNMI_PASSWORD",
                    "profile": "openconfig",
                    "tls": "insecure",
                    "site_id": site,
                },
                "targets": targets,
            },
            indent=2,
        )
        + "\n"
    )
    log.info(
        "%d lab devices on ports %d-%d; targets in %s",
        len(servers),
        base_port,
        base_port + len(servers) - 1,
        out,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    for s in servers:
        await s.stop(1)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.gnmi")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="stream telemetry from the targets file")
    c.add_argument("--stdout", action="store_true", help="print events; no Kafka or database")
    lb = sub.add_parser("lab", help="run gNMI lab devices for the simulator topology")
    lb.add_argument("--out", type=Path, default=Path("lab/targets.local.json"))
    lb.add_argument("--base-port", type=int, default=57400)
    lb.add_argument("--host", default="localhost", help="hostname written into the targets file")
    lb.add_argument("--password", default="admin", help="lab devices' password (lab only)")
    lb.add_argument("--count", type=int, default=0, help="synthetic devices instead of the lab")
    lb.add_argument("--interfaces", type=int, default=32, help="interfaces per synthetic device")
    args = ap.parse_args(argv)
    configure_logging(get_settings().log_level)
    if args.cmd == "collect":
        from prometheus_client import start_http_server

        if not args.stdout:
            start_http_server(get_settings().metrics_port)
        return asyncio.run(collect(args.stdout))
    return asyncio.run(
        lab(args.out, args.base_port, args.host, args.password, args.count, args.interfaces)
    )


if __name__ == "__main__":
    raise SystemExit(main())
