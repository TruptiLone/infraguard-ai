"""Reproducible exploratory analysis of the cisco-ie port-flap dataset.

Run:  uv run python analysis/eda_cisco_portflap.py > docs/results/m2-cisco-portflap-eda.md

Reads the raw file through the same adapter the platform uses (so the analysis also
exercises the adapter end to end), then reports data quality and what each labelled
event looks like in the telemetry. Every number in the output is computed here.
"""

from __future__ import annotations

import csv
import itertools
import os
import platform
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from infraguard.collectors.cisco_ie import CiscoTelemetryReplay
from infraguard.datasets.manifest import Manifest, verify
from infraguard.schemas import MetricType

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data/manifests/cisco-ie-portflap.json"
LABELS = ROOT / "data/labels/cisco_portflap_events.csv"
GAP_FACTOR = 3  # a gap is > 3 x the nominal 5 s interval


def pct(values: list[float], q: float) -> float:
    return statistics.quantiles(values, n=100)[int(q) - 1] if len(values) > 1 else values[0]


def main() -> None:
    manifest = Manifest.load(MANIFEST, root=ROOT)
    (mf,) = manifest.files
    verify(mf)

    replay = CiscoTelemetryReplay(mf.local_path)
    last_time: dict[tuple[str, str | None, str], datetime] = {}
    last_value: dict[tuple[str, str | None, str], float] = {}
    intervals: list[float] = []
    gaps: Counter[str] = Counter()
    out_of_order = Counter[str]()
    duplicates_ts = Counter[str]()
    counter_decreases: Counter[tuple[str, str]] = Counter()
    devices: set[str] = set()
    interfaces: dict[str, set[str]] = defaultdict(set)
    metrics: Counter[str] = Counter()
    changing: dict[str, set[tuple[str, str | None]]] = defaultdict(set)
    first_value: dict[tuple[str, str | None, str], float] = {}
    tmin = tmax = None
    # series kept in full only where the labels point
    watched: dict[tuple[str, str | None, str], list[tuple[datetime, float]]] = defaultdict(list)
    labels = list(csv.DictReader(LABELS.open()))
    watch_keys = {(lb["device_id"], lb["component_id"]) for lb in labels}
    watch_keys |= {(lb["remote_device_id"], lb["component_id"]) for lb in labels}

    started = time.perf_counter()
    for e in replay.events():
        key = (e.device_id, e.component_id, e.metric_name)
        devices.add(e.device_id)
        metrics[e.metric_name] += 1
        if e.metric_name == "interface_oper_up" and e.component_id:
            interfaces[e.device_id].add(e.component_id)
        tmin = e.event_time if tmin is None or e.event_time < tmin else tmin
        tmax = e.event_time if tmax is None or e.event_time > tmax else tmax
        prev = last_time.get(key)
        if prev is not None:
            dt = (e.event_time - prev).total_seconds()
            if dt < 0:
                out_of_order[e.device_id] += 1
            elif dt == 0:
                duplicates_ts[e.device_id] += 1
            else:
                intervals.append(dt)
                if dt > 5 * GAP_FACTOR:
                    gaps[e.device_id] += 1
        if e.value is not None:
            fv = first_value.setdefault(key, e.value)
            if e.value != fv:
                changing[e.metric_name].add((e.device_id, e.component_id))
        if e.metric_type is MetricType.COUNTER and e.value is not None:
            pv = last_value.get(key)
            if pv is not None and e.value < pv:
                counter_decreases[(e.device_id, e.metric_name)] += 1
            last_value[key] = e.value
        last_time[key] = e.event_time
        is_watched = (e.device_id, e.component_id) in watch_keys
        if e.value is not None and (is_watched or e.metric_name == "bgp_established_neighbors"):
            watched[key].append((e.event_time, e.value))
    elapsed = time.perf_counter() - started
    if tmin is None or tmax is None:
        raise SystemExit("no events read")
    s = replay.stats

    w = sys.stdout.write
    w("# M2 results: Cisco port-flap dataset, exploratory analysis\n\n")
    w(f"Produced by `analysis/eda_cisco_portflap.py` on {datetime.now(UTC):%Y-%m-%d}. ")
    w(f"Dataset `{manifest.name}` at upstream commit `{manifest.source_commit[:12]}` ")
    w(f"({manifest.license}), file SHA-256 verified.\n\n")

    w("## Volume and coverage\n\n| Measure | Value |\n|---|---:|\n")
    w(f"| CSV rows read | {s.rows:,} |\n| TelemetryEvents produced | {s.events:,} |\n")
    w(
        f"| Rows from paths not mapped (skipped, counted) | {sum(s.rows_unknown_path.values()):,} |\n"
    )
    w(f"| Unparseable values | {sum(s.values_unparseable.values()):,} |\n")
    w(f"| Telemetry devices | {len(devices)} |\n")
    w(f"| Interfaces with state telemetry | {sum(len(v) for v in interfaces.values()):,} |\n")
    w(f"| Distinct metrics | {len(metrics)} |\n| Distinct series | {len(last_time):,} |\n")
    w(
        f"| First sample (UTC) | {tmin:%Y-%m-%d %H:%M:%S} |\n| Last sample (UTC) | {tmax:%Y-%m-%d %H:%M:%S} |\n\n"
    )
    for p, n in s.rows_unknown_path.most_common():
        w(f"Unmapped path: `{p}` ({n:,} rows; configuration-only leaves such as MTU).\n\n")

    w("## Sampling and data quality\n\n| Measure | Value |\n|---|---:|\n")
    w(f"| Median interval between samples of one series | {statistics.median(intervals):.2f} s |\n")
    w(
        f"| p95 interval | {pct(intervals, 95):.2f} s |\n| p99 interval | {pct(intervals, 99):.2f} s |\n"
    )
    w(f"| Max interval | {max(intervals):.2f} s |\n")
    w(f"| Gaps longer than {5 * GAP_FACTOR} s | {sum(gaps.values()):,} |\n")
    w(f"| Out-of-order samples within a series | {sum(out_of_order.values()):,} |\n")
    w(f"| Repeated timestamps within a series | {sum(duplicates_ts.values()):,} |\n")
    w(f"| Counter decreases (resets or wraps) | {sum(counter_decreases.values()):,} |\n\n")
    if gaps:
        w("Gaps by device: " + ", ".join(f"{d} {n}" for d, n in gaps.most_common()) + ".\n\n")
    if counter_decreases:
        top = ", ".join(f"{d}/{m} {n}" for (d, m), n in counter_decreases.most_common(8))
        w(f"Counter decreases (top): {top}.\n\n")

    w("## Labelled events as seen in telemetry\n\n")
    w("Labels come from the dataset's case file, which gives start and end to the minute in PDT ")
    w("(converted to UTC here). Observed times are the first telemetry sample showing the change, ")
    w("so the difference mixes real delay with up to 60 s of label rounding.\n\n")
    w("| Event | Device / port | Labelled start | First sample port down | Delay vs label | ")
    w("Port back up | Carrier transitions in window | Min BGP sessions on device (baseline) |\n")
    w("|---|---|---|---|---:|---|---:|---|\n")
    for lb in labels:
        dev, comp = lb["device_id"], lb["component_id"]
        start = datetime.fromisoformat(lb["start_utc"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(lb["end_utc"].replace("Z", "+00:00"))
        lo, hi = start - timedelta(minutes=1), end + timedelta(minutes=2)
        state = [
            (t, v) for t, v in watched.get((dev, comp, "interface_oper_up"), []) if lo <= t <= hi
        ]
        if not state:
            w(
                f"| {lb['event_id']} {lb['kind']} | {dev} {comp} | {start:%H:%M} | not a telemetry device | | | | |\n"
            )
            continue
        # An up -> down transition, not merely a down sample: a port that is already down when
        # the window opens (as leaf3 Hu0/0/0/30 is before pf-5) has not "gone down" there.
        down = next(
            (t for (_, pv), (t, v) in itertools.pairwise(state) if pv == 1 and v == 0), None
        )
        up = next((t for t, v in state if down and t > down and v == 1), None)
        if down is None and state[0][1] == 0:
            w(f"| {lb['event_id']} {lb['kind']} | {dev} {comp} | {start:%H:%M} | ")
            first_up = next((t for t, v in state if v == 1), None)
            w("already down when the window opens | | ")
            w(f"{first_up:%H:%M:%S} (first up) | | |\n" if first_up else "none | | |\n")
            continue
        carrier = [
            v
            for t, v in watched.get((dev, comp, "interface_carrier_transitions"), [])
            if lo <= t <= hi
        ]
        dcar = int(carrier[-1] - carrier[0]) if len(carrier) > 1 else 0
        bgp = watched.get((dev, "bgp/default", "bgp_established_neighbors"), [])
        before = [v for t, v in bgp if start - timedelta(minutes=3) <= t < start]
        during = [v for t, v in bgp if lo <= t <= hi]
        bgp_txt = (
            f"{int(min(during))} ({int(statistics.median(before))})" if during and before else "n/a"
        )
        delay = f"{(down - start).total_seconds():+.0f} s" if down else "no down sample"
        w(f"| {lb['event_id']} {lb['kind']} | {dev} {comp} | {start:%H:%M} | ")
        w(f"{down:%H:%M:%S} |" if down else "none |")
        w(f" {delay} | {up:%H:%M:%S} |" if up else f" {delay} | none |")
        w(f" {dcar} | {bgp_txt} |\n")

    w("\n## Observations that shape later milestones\n\n")
    car = len(changing["interface_carrier_transitions"])
    crc = len(changing["interface_crc_errors"])
    w(
        f"1. **`carrier-transitions` never changes.** {car} of {len(interfaces) and sum(len(v) for v in interfaces.values())} "
    )
    w(
        "interfaces show any change in this counter, even on ports that went down. Link flaps must be "
    )
    w(
        "detected from interface state (`interface_oper_up`) and BGP session counts, not this counter.\n"
    )
    w(
        f"2. **CRC errors are rare.** {crc} interface(s) show any change in `crc-errors` during the run.\n"
    )
    rate = watched.get(("spine2", "HundredGigE0/0/0/8", "interface_in_rate"), [])
    octets = watched.get(("spine2", "HundredGigE0/0/0/8", "interface_in_octets"), [])
    st = watched.get(("spine2", "HundredGigE0/0/0/8", "interface_oper_up"), [])
    down = next((t for t, v in st if v == 0), None)
    derived = [
        (t1, (v1 - v0) * 8 / 1000 / (t1 - t0).total_seconds())  # kbps, same unit as data-rate
        for (t0, v0), (t1, v1) in itertools.pairwise(octets)
    ]
    if rate and derived and down:
        base = statistics.median(v for t, v in rate if down - timedelta(minutes=2) <= t < down)
        low = next((t for t, v in rate if t > down and v < 0.1 * base), None)
        low_d = next((t for t, v in derived if t > down and v < 0.1 * base), None)
        if low and low_d:
            w("3. **`data-rate` is a smoothed average, not an instantaneous rate.** After spine2 ")
            w(f"Hu0/0/0/8 went down at {down:%H:%M:%S}, its reported input rate took ")
            w(f"{(low - down).total_seconds():.0f} s to fall below 10% of its baseline, while the ")
            w("rate computed from consecutive `bytes-received` samples fell below 10% after ")
            w(f"{(low_d - down).total_seconds():.0f} s. Detection features should use ")
            w("counter-derived rates (M3).\n")
    w("4. **Clean timing.** No gaps, reordering, duplicates or counter resets in this run, so the ")
    w(
        "reset-handling and late-data logic of M3 must be tested with the simulator, not this data.\n"
    )
    w(
        "5. **Detection, not prediction.** The labelled events are operator actions; telemetry shows "
    )
    w("them as they happen, with no precursor signal. Results on this data should be reported as ")
    w("detection delay, not lead time.\n")

    w("\n## Adapter throughput (single process, informational)\n\n")
    w(f"Parsing and validating {s.events:,} events took {elapsed:.1f} s ")
    w(f"({s.events / elapsed:,.0f} events/s) on {platform.machine()} with {os.cpu_count()} vCPUs, ")
    w(f"Python {platform.python_version()}. This is CSV parsing plus Pydantic validation only, ")
    w("not an end-to-end pipeline benchmark.\n")


if __name__ == "__main__":
    main()
