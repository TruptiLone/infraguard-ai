"""Measure incident correlation on scripted fault scenarios (M7).

    uv run python benchmarks/correlation_scenarios.py > docs/results/m7-correlation.md

A 52-device leaf-spine fabric (4 spines, 16 leaves, 32 single-homed hosts), 24 hours per run,
5 seeds per load level, 10 noise alerts per hour. Settings (120 s window, 10 minute resolve)
were fixed before the first run. Every number is computed by this script.
"""

from __future__ import annotations

import os
import platform
import random
import sys
import time
from dataclasses import fields
from datetime import UTC, datetime

from infraguard.correlation.correlator import CorrelationConfig, Correlator
from infraguard.correlation.evaluate import CorrelationReport, evaluate
from infraguard.correlation.scenarios import generate
from infraguard.simulator import build_leaf_spine
from infraguard.topology import FabricGraph

SEEDS = range(1, 6)
LOADS = [2, 10, 30]  # real faults per hour
NOISE_PER_HOUR = 10
HOURS = 24
MODES = ["none", "time", "hops", "links"]


def total(reports: list[CorrelationReport]) -> CorrelationReport:
    return CorrelationReport(
        **{f.name: sum(getattr(r, f.name) for r in reports) for f in fields(CorrelationReport)}
    )


def main() -> None:
    graph = FabricGraph.from_topology(build_leaf_spine(spines=4, leaves=16, hosts_per_leaf=2))
    w = sys.stdout.write
    w("# M7 results: incident correlation on scripted fault scenarios\n\n")
    w(
        f"Produced by `benchmarks/correlation_scenarios.py` on {datetime.now(UTC):%Y-%m-%d}. "
        f"Machine: {platform.machine()}, {os.cpu_count()} vCPUs, Python "
        f"{platform.python_version()}. Fabric: {graph.graph.number_of_nodes()} devices, "
        f"{graph.graph.number_of_edges()} links (4 spines, 16 leaves, 32 single-homed hosts). "
        f"Each cell sums {len(SEEDS)} seeds x {HOURS} h. Faults are a random mix of device down, "
        f"link down and degraded optics, plus {NOISE_PER_HOUR} unrelated noise alerts per hour. "
        "Window 120 s, resolve after 10 quiet minutes; fixed before the first run.\n\n"
    )
    w(
        "Modes: **none** = one incident per alert; **time** = group anything within the window; "
        "**hops** = group devices within 1 hop (BFS radius); **links** = group alerts that touch "
        "the same link in the inventory (the default).\n\n"
    )
    w(
        "| Faults/h | Mode | Alerts | Incidents | Reduction (all / real) | Missed faults | "
        "Split faults | Mixed incidents | Root cause correct | Noise kept apart | Time |\n"
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n"
    )
    for load in LOADS:
        scenarios = [
            generate(
                graph,
                hours=HOURS,
                faults_per_hour=load,
                noise_per_hour=NOISE_PER_HOUR,
                seed=seed,
            )
            for seed in SEEDS
        ]
        for mode in MODES:
            reports = []
            t0 = time.perf_counter()
            for sc in scenarios:
                if mode == "none":
                    from infraguard.correlation.model import Incident

                    incs = [
                        Incident(Incident.id_for(a), a.time, a.time, [a], root_device=a.device_id)
                        for a in sc.alerts
                    ]
                else:
                    incs = Correlator(graph, CorrelationConfig(relate=mode)).run(sc.alerts)
                reports.append(evaluate(sc, incs))
            elapsed = time.perf_counter() - t0
            r = total(reports)
            w(
                f"| {load} | {mode} | {r.alerts:,} | {r.incidents:,} | "
                f"{r.reduction:.2f} / {r.real_reduction:.2f} | "
                f"{r.missed_faults} of {r.real_faults} ({100 * r.missed_faults / r.real_faults:.1f}%) | "
                f"{r.split_faults} | {r.mixed_incidents} | {r.root_correct} of {r.led_incidents} | "
                f"{r.noise_alone} of {r.noise_alerts} | {elapsed:.2f} s |\n"
            )

    # Determinism: the same alerts in a shuffled order give the same incident IDs.
    sc = generate(graph, hours=HOURS, faults_per_hour=10, noise_per_hour=NOISE_PER_HOUR, seed=1)
    first = {i.incident_id for i in Correlator(graph).run(sc.alerts)}
    shuffled = list(sc.alerts)
    random.Random(99).shuffle(shuffled)  # noqa: S311
    second = {i.incident_id for i in Correlator(graph).run(shuffled + shuffled[:50])}
    w(
        f"\nReplay check: the 10 faults/h, seed 1 alerts, shuffled and with 50 duplicates "
        f"added, gave {len(second)} incidents; {len(first & second)} of {len(first)} incident "
        f"IDs are identical to the first run.\n"
    )


if __name__ == "__main__":
    main()
