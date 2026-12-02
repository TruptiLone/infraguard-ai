"""CLI: ``python -m infraguard.simulator --steps 60 > events.jsonl``.

Events go to stdout as JSON lines; ground truth goes to a separate file so labels never mix
with model inputs.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from infraguard.simulator import FaultKind, Scenario, Simulator, build_leaf_spine


def demo_scenarios() -> list[Scenario]:
    """A small, fixed set of faults for demos and end-to-end tests."""
    return [
        Scenario(FaultKind.CRC_BURST, "leaf-02", 20, 30, component_id="Ethernet1"),
        Scenario(FaultKind.OPTICAL_DEGRADATION, "spine-01", 10, 50, component_id="Ethernet3"),
        Scenario(FaultKind.DEVICE_SILENT, "leaf-04", 35, 45),
        Scenario(FaultKind.REBOOT, "host-01", 40, 42),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=60)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--interval-seconds", type=float, default=10.0)
    parser.add_argument("--start", default="2026-01-01T00:00:00+00:00")
    parser.add_argument("--no-faults", action="store_true")
    parser.add_argument("--truth", type=Path, help="write ground truth JSON here")
    args = parser.parse_args(argv)

    from datetime import timedelta

    sim = Simulator(
        build_leaf_spine(),
        seed=args.seed,
        start=datetime.fromisoformat(args.start).astimezone(UTC),
        interval=timedelta(seconds=args.interval_seconds),
        scenarios=() if args.no_faults else demo_scenarios(),
    )
    out = sys.stdout
    for event in sim.events(args.steps):
        out.write(event.model_dump_json())
        out.write("\n")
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
