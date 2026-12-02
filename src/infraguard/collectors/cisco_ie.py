"""Replay adapter for the Cisco Innovation Edge public telemetry dataset.

The dataset (https://github.com/cisco-ie/telemetry, CDLA-Permissive-1.0) was collected with
IOS-XR model-driven telemetry from a 15-device leaf-spine lab. Each CSV row is one sample of
one YANG *encoding path* (for example interface generic counters) for one device and one
interface or node. The CSV is "wide": it has a column for every leaf of every path, and only
the columns of the row's own path are filled.

This adapter keeps only the leaves listed in ``PATHS`` and emits one TelemetryEvent per
non-empty value. Anything it does not understand is counted in ``ReplayStats``, never
silently dropped and never turned into a zero.
"""

from __future__ import annotations

import csv
import gzip
import heapq
import io
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from infraguard.schemas import MetricType, TelemetryEvent

C, G = MetricType.COUNTER, MetricType.GAUGE

# column -> (metric_name, metric_type, unit)
Leaf = tuple[str, MetricType, str]


@dataclass(frozen=True, slots=True)
class PathSpec:
    """How to read one YANG encoding path."""

    component_column: str | None  # where the interface / node name lives
    component_prefix: str = ""  # used when the path has no per-row component
    leaves: dict[str, Leaf] = field(default_factory=dict)
    states: dict[str, str] = field(default_factory=dict)  # column -> metric (1 = up, 0 = not up)


_IFSTATS = "Cisco-IOS-XR-infra-statsd-oper:infra-statistics/interfaces/interface/latest"

PATHS: dict[str, PathSpec] = {
    f"{_IFSTATS}/generic-counters": PathSpec(
        "interface-name",
        leaves={
            "bytes-received": ("interface_in_octets", C, "bytes"),
            "bytes-sent": ("interface_out_octets", C, "bytes"),
            "packets-received": ("interface_in_packets", C, "packets"),
            "packets-sent": ("interface_out_packets", C, "packets"),
            "crc-errors": ("interface_crc_errors", C, "errors"),
            "input-errors": ("interface_in_errors", C, "errors"),
            "output-errors": ("interface_out_errors", C, "errors"),
            "input-drops": ("interface_in_drops", C, "packets"),
            "output-drops": ("interface_out_drops", C, "packets"),
            "input-queue-drops": ("interface_in_queue_drops", C, "packets"),
            "output-queue-drops": ("interface_out_queue_drops", C, "packets"),
            "carrier-transitions": ("interface_carrier_transitions", C, "transitions"),
        },
    ),
    f"{_IFSTATS}/data-rate": PathSpec(
        "interface-name",
        leaves={
            "input-data-rate": ("interface_in_rate", G, "kbps"),
            "output-data-rate": ("interface_out_rate", G, "kbps"),
            "input-packet-rate": ("interface_in_packet_rate", G, "pps"),
            "output-packet-rate": ("interface_out_packet_rate", G, "pps"),
            "input-load": ("interface_in_load", G, "of_255"),
            "output-load": ("interface_out_load", G, "of_255"),
            "bandwidth": ("interface_bandwidth", G, "kbps"),
        },
    ),
    "Cisco-IOS-XR-pfi-im-cmd-oper:interfaces/interface-briefs/interface-brief": PathSpec(
        "interface-name",
        states={"state": "interface_oper_up", "line-state": "interface_line_up"},
    ),
    "Cisco-IOS-XR-wdsysmon-fd-oper:system-monitoring/cpu-utilization": PathSpec(
        "node-name",
        leaves={
            "total-cpu-one-minute": ("cpu_utilization", G, "percent"),
            "total-cpu-five-minute": ("cpu_utilization_5m", G, "percent"),
        },
    ),
    "Cisco-IOS-XR-nto-misc-oper:memory-summary/nodes/node/summary": PathSpec(
        "node-name",
        leaves={
            "free-physical-memory": ("memory_free", G, "bytes"),
            "ram-memory": ("memory_total", G, "bytes"),
        },
    ),
    "Cisco-IOS-XR-fib-common-oper:fib-statistics/nodes/node/drops": PathSpec(
        "node-name",
        leaves={
            "total-number-of-drop-packets": ("fib_drops", C, "packets"),
            "no-route-packets": ("fib_no_route_drops", C, "packets"),
        },
    ),
    (
        "Cisco-IOS-XR-ipv4-bgp-oper:bgp/instances/instance/instance-active/default-vrf/process-info"
    ): PathSpec(
        "instance-name",
        component_prefix="bgp/",
        leaves={
            "global__established-neighbors-count-total": (
                "bgp_established_neighbors",
                G,
                "sessions",
            ),
            "global__neighbors-count-total": ("bgp_configured_neighbors", G, "sessions"),
            "vrf__update-messages-received": ("bgp_updates_received", C, "messages"),
        },
    ),
    (
        "Cisco-IOS-XR-ip-rib-ipv4-oper:rib/vrfs/vrf/afs/af/safs/saf/ip-rib-route-table-names/"
        "ip-rib-route-table-name/protocol/bgp/as/information"
    ): PathSpec(
        "vrf-name",
        component_prefix="rib-bgp/",
        leaves={
            "active-routes-count": ("rib_bgp_active_routes", G, "routes"),
            "paths-count": ("rib_bgp_paths", G, "paths"),
        },
    ),
}

UP_STATE = "im-state-up"


@dataclass
class ReplayStats:
    rows: int = 0
    events: int = 0
    rows_unknown_path: Counter[str] = field(default_factory=Counter)
    values_unparseable: Counter[str] = field(default_factory=Counter)
    rows_missing_component: int = 0


def ns_to_utc(ns: int) -> datetime:
    """Nanoseconds since the epoch -> aware UTC datetime (microsecond precision)."""
    seconds, rem = divmod(ns, 1_000_000_000)
    return datetime.fromtimestamp(seconds, UTC).replace(microsecond=rem // 1000)


def _open(path: Path) -> IO[str]:
    if path.suffix == ".gz":
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8", newline="")
    return path.open("r", encoding="utf-8", newline="")


class CiscoTelemetryReplay:
    """Stream TelemetryEvents from a cisco-ie/telemetry CSV (plain or gzip)."""

    def __init__(
        self,
        path: Path,
        *,
        source: str = "cisco-ie-portflap",
        site_id: str = "cisco-ie-lab",
    ) -> None:
        self.path = path
        self.source = source
        self.site_id = site_id
        self.stats = ReplayStats()

    def events(self, limit_rows: int | None = None) -> Iterator[TelemetryEvent]:
        with _open(self.path) as fh:
            for row in csv.DictReader(fh):
                if limit_rows is not None and self.stats.rows >= limit_rows:
                    return
                self.stats.rows += 1
                for event in self._row_events(row):
                    self.stats.events += 1
                    yield event

    def time_ordered_events(self) -> Iterator[TelemetryEvent]:
        """Events in event-time order, the way a live device stream delivers them.

        The CSV is grouped by encoding path (all FIB rows, then all data-rate rows, ...),
        so file order jumps back up to an hour at each new path. A streaming job with a
        watermark would drop most of that as late data. Each path's rows are time-sorted,
        so a k-way merge of one cursor per path restores global order in constant memory.
        Rows with unknown paths are skipped without being counted in this mode.
        """
        streams = [self._path_events(path) for path in PATHS]
        yield from heapq.merge(*streams, key=lambda e: e.event_time)

    def _path_events(self, path: str) -> Iterator[TelemetryEvent]:
        last: datetime | None = None
        with _open(self.path) as fh:
            for row in csv.DictReader(fh):
                if row.get("EncodingPath") != path:
                    continue
                self.stats.rows += 1
                for event in self._row_events(row):
                    if last is not None and event.event_time < last:
                        raise ValueError(f"{path} rows are not time-sorted; cannot merge")
                    last = event.event_time
                    self.stats.events += 1
                    yield event

    def _row_events(self, row: dict[str, str]) -> Iterator[TelemetryEvent]:
        path = row.get("EncodingPath", "")
        spec = PATHS.get(path)
        if spec is None:
            self.stats.rows_unknown_path[path] += 1
            return
        component_raw = row.get(spec.component_column or "", "") if spec.component_column else ""
        if spec.component_column and not component_raw:
            self.stats.rows_missing_component += 1
            return
        component = f"{spec.component_prefix}{component_raw}" if component_raw else None
        event_time = ns_to_utc(int(row["time"]))
        device = row["Producer"]

        def make(metric: str, mtype: MetricType, value: float, unit: str) -> TelemetryEvent:
            return TelemetryEvent(
                source=self.source,
                device_id=device,
                site_id=self.site_id,
                component_id=component,
                event_time=event_time,
                metric_name=metric,
                metric_type=mtype,
                value=value,
                unit=unit,
            )

        for column, (metric, mtype, unit) in spec.leaves.items():
            raw = row.get(column, "")
            if raw == "":
                continue  # leaf not reported in this sample: absent, not zero
            try:
                value = float(raw)
            except ValueError:
                self.stats.values_unparseable[column] += 1
                continue
            if not math.isfinite(value) or (mtype is C and value < 0):
                self.stats.values_unparseable[column] += 1
                continue
            yield make(metric, mtype, value, unit)

        for column, metric in spec.states.items():
            raw = row.get(column, "")
            if raw:
                yield make(metric, G, 1.0 if raw == UP_STATE else 0.0, "bool")
