"""CLI for the simulator.

Examples::

    python -m infraguard.simulator --steps 60 > events.jsonl          # file output
    python -m infraguard.simulator --kafka --realtime --steps 0       # live, forever

Events go to stdout (JSON lines) or Kafka; ground truth goes to a separate file so labels
never mix with model inputs.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from infraguard.common.kafka import client_config
from infraguard.schemas import TelemetryEvent
from infraguard.simulator import FaultKind, Scenario, Simulator, build_leaf_spine


def demo_scenarios() -> list[Scenario]:
    """A small, fixed set of faults for demos and end-to-end tests."""
    return [
        Scenario(FaultKind.CRC_BURST, "leaf-02", 20, 30, component_id="Ethernet1"),
        Scenario(FaultKind.OPTICAL_DEGRADATION, "spine-01", 10, 50, component_id="Ethernet3"),
        Scenario(FaultKind.DEVICE_SILENT, "leaf-04", 35, 45),
        Scenario(FaultKind.REBOOT, "host-01", 40, 42),
    ]


def publish_to_kafka(
    events: Iterable[TelemetryEvent], kafka: str | Mapping[str, str], topic: str
) -> int:
    """Produce events keyed by device_id with an idempotent, acks=all producer.

    ``kafka`` is a bootstrap address (plaintext, tests) or the client options from
    ``infraguard.common.kafka.client_config``.
    """
    from confluent_kafka import Producer

    base = {"bootstrap.servers": kafka} if isinstance(kafka, str) else dict(kafka)
    producer = Producer({**base, "enable.idempotence": True, "acks": "all", "linger.ms": 20})
    sent = 0
    for event in events:
        while True:
            try:
                producer.produce(topic, value=event.to_json_bytes(), key=event.to_kafka_key())
                break
            except BufferError:  # local queue full: back-pressure instead of dropping
                producer.poll(0.5)
        producer.poll(0)
        sent += 1
    if producer.flush(30):
        raise RuntimeError("not all events were acknowledged by Kafka")
    return sent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="InfraGuard fleet simulator")
    parser.add_argument("--steps", type=int, default=60, help="0 = run forever (with --realtime)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--interval-seconds", type=float, default=10.0)
    parser.add_argument("--start", help="ISO timestamp; default 2026-01-01, or now if --realtime")
    parser.add_argument("--no-faults", action="store_true")
    parser.add_argument("--realtime", action="store_true", help="sleep one interval per step")
    parser.add_argument("--kafka", action="store_true", help="publish to Kafka instead of stdout")
    parser.add_argument("--truth", type=Path, help="write ground truth JSON here")
    args = parser.parse_args(argv)

    if args.start:
        start = datetime.fromisoformat(args.start).astimezone(UTC)
    elif args.realtime:
        start = datetime.now(UTC).replace(microsecond=0)
    else:
        start = datetime(2026, 1, 1, tzinfo=UTC)
    sim = Simulator(
        build_leaf_spine(),
        seed=args.seed,
        start=start,
        interval=timedelta(seconds=args.interval_seconds),
        scenarios=() if args.no_faults else demo_scenarios(),
    )
    if args.truth:
        truth = [
            {
                **asdict(g),
                "start_time": g.start_time.isoformat(),
                "end_time": g.end_time.isoformat(),
            }
            for g in sim.ground_truth()
        ]
        args.truth.write_text(json.dumps(truth, indent=2))

    if args.steps == 0 and not args.realtime:
        parser.error("--steps 0 (forever) requires --realtime")
    steps = sys.maxsize if args.steps == 0 else args.steps

    def batches() -> Iterable[list[TelemetryEvent]]:
        for step, batch in sim.steps(steps):
            if args.realtime:
                delay = (sim.time_at(step) - datetime.now(UTC)).total_seconds()
                if delay > 0:
                    time.sleep(delay)
            yield batch

    if args.kafka:
        from infraguard.common.settings import get_settings

        settings = get_settings()
        if args.realtime:  # publish each step as soon as it is due
            for batch in batches():
                publish_to_kafka(batch, client_config(settings), settings.topic_telemetry_raw)
        else:
            publish_to_kafka(
                itertools.chain.from_iterable(batches()),
                client_config(settings),
                settings.topic_telemetry_raw,
            )
    else:
        for batch in batches():
            sys.stdout.writelines(e.model_dump_json() + "\n" for e in batch)
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
