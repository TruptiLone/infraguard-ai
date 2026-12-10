"""From gNMI notifications to InfraGuard telemetry events, per platform *profile*.

Devices publish the same facts under different paths: OpenConfig models
(``/interfaces/interface[name=*]/state/counters/in-octets``) or a vendor's native model
(``/interface[name=*]/statistics/in-octets`` on Nokia SR Linux). A profile lists what to
subscribe to and how each leaf maps to a metric, so adding a platform is data, not code.

Leaves no rule knows are counted (``Mapper.unknown``) and dropped, as in the M2 replay.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import ValidationError
from pygnmi.spec.v080 import gnmi_pb2

from infraguard.gnmi.paths import Elem, Path, from_proto, match, parse
from infraguard.schemas import MetricType, TelemetryEvent

SOURCE = "gnmi"


class Mode(StrEnum):
    SAMPLE = "sample"  # the device sends the value every interval, changed or not
    ON_CHANGE = "on_change"  # the device sends the value when it changes


@dataclass(frozen=True, slots=True)
class Subscription:
    path: Path
    mode: Mode


@dataclass(frozen=True, slots=True)
class MetricRule:
    pattern: Path
    metric: str
    mtype: MetricType
    unit: str
    component_key: str | None  # which captured key names the component; None = device level
    convert: Callable[[Any], float | None]


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    subscriptions: tuple[Subscription, ...]
    metrics: tuple[MetricRule, ...]
    boot: Path | None  # a leaf whose value changes on every reboot
    config_paths: tuple[Path, ...]  # what a config snapshot reads with Get


def number(v: Any) -> float | None:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, int | float):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)  # JSON_IETF sends 64-bit integers as strings
        except ValueError:
            return None
    return None


def up_down(v: Any) -> float | None:
    if not isinstance(v, str):
        return None
    return 1.0 if v.upper() == "UP" else 0.0  # DOWN, LOWER_LAYER_DOWN, TESTING, ...


def _rule(
    path: str, metric: str, mtype: MetricType, unit: str, comp: str | None, conv: Any = number
) -> MetricRule:
    return MetricRule(parse(path), metric, mtype, unit, comp, conv)


_C, _G = MetricType.COUNTER, MetricType.GAUGE
_OC_CNT = "/interfaces/interface[name=*]/state/counters/"

OPENCONFIG = Profile(
    name="openconfig",
    subscriptions=(
        Subscription(parse("/interfaces/interface[name=*]/state/counters"), Mode.SAMPLE),
        Subscription(parse("/interfaces/interface[name=*]/state/oper-status"), Mode.ON_CHANGE),
        Subscription(
            parse("/components/component[name=*]/cpu/utilization/state/instant"), Mode.SAMPLE
        ),
        Subscription(parse("/components/component[name=*]/state/temperature/instant"), Mode.SAMPLE),
        Subscription(
            parse(
                "/components/component[name=*]/transceiver/physical-channels"
                "/channel[index=*]/state/input-power/instant"
            ),
            Mode.SAMPLE,
        ),
        Subscription(parse("/system/state/boot-time"), Mode.ON_CHANGE),
    ),
    metrics=(
        _rule(_OC_CNT + "in-octets", "interface_in_octets", _C, "bytes", "name"),
        _rule(_OC_CNT + "out-octets", "interface_out_octets", _C, "bytes", "name"),
        _rule(_OC_CNT + "in-errors", "interface_in_errors", _C, "errors", "name"),
        _rule(_OC_CNT + "out-errors", "interface_out_errors", _C, "errors", "name"),
        _rule(_OC_CNT + "in-discards", "interface_in_drops", _C, "packets", "name"),
        _rule(_OC_CNT + "out-discards", "interface_out_drops", _C, "packets", "name"),
        _rule(_OC_CNT + "in-fcs-errors", "interface_crc_errors", _C, "errors", "name"),
        _rule(
            "/interfaces/interface[name=*]/state/oper-status",
            "interface_oper_up",
            _G,
            "bool",
            "name",
            up_down,
        ),
        _rule(
            "/components/component[name=*]/cpu/utilization/state/instant",
            "cpu_utilization",
            _G,
            "percent",
            None,
        ),
        _rule(
            "/components/component[name=*]/state/temperature/instant",
            "temperature",
            _G,
            "celsius",
            "name",
        ),
        _rule(
            "/components/component[name=*]/transceiver/physical-channels"
            "/channel[index=*]/state/input-power/instant",
            "optical_rx_power",
            _G,
            "dBm",
            "name",
        ),
    ),
    boot=parse("/system/state/boot-time"),
    config_paths=(parse("/system"), parse("/interfaces")),
)

_SRL_STATS = "/interface[name=*]/statistics/"

# Nokia SR Linux native model. Confirmed on SR Linux 24.10.1 by the Containerlab job in CI
# (docs/results/m8-gnmi-collector.md).
SRL_NATIVE = Profile(
    name="srl-native",
    subscriptions=(
        Subscription(parse("/interface[name=*]/statistics"), Mode.SAMPLE),
        Subscription(parse("/interface[name=*]/oper-state"), Mode.ON_CHANGE),
        Subscription(parse("/platform/control[slot=*]/cpu[index=*]/total/instant"), Mode.SAMPLE),
        Subscription(parse("/system/information/last-booted"), Mode.ON_CHANGE),
    ),
    metrics=(
        _rule(_SRL_STATS + "in-octets", "interface_in_octets", _C, "bytes", "name"),
        _rule(_SRL_STATS + "out-octets", "interface_out_octets", _C, "bytes", "name"),
        _rule(_SRL_STATS + "in-error-packets", "interface_in_errors", _C, "errors", "name"),
        _rule(_SRL_STATS + "out-error-packets", "interface_out_errors", _C, "errors", "name"),
        _rule(_SRL_STATS + "in-discarded-packets", "interface_in_drops", _C, "packets", "name"),
        _rule(_SRL_STATS + "out-discarded-packets", "interface_out_drops", _C, "packets", "name"),
        _rule(_SRL_STATS + "in-fcs-error-packets", "interface_crc_errors", _C, "errors", "name"),
        _rule("/interface[name=*]/oper-state", "interface_oper_up", _G, "bool", "name", up_down),
        _rule(
            "/platform/control[slot=*]/cpu[index=*]/total/instant",
            "cpu_utilization",
            _G,
            "percent",
            None,
        ),
    ),
    boot=parse("/system/information/last-booted"),
    config_paths=(parse("/system"), parse("/interface")),
)

PROFILES = {p.name: p for p in (OPENCONFIG, SRL_NATIVE)}


def decode(tv: gnmi_pb2.TypedValue) -> Any:
    """A gNMI TypedValue as a Python value (JSON values decoded)."""
    kind = tv.WhichOneof("value")
    if kind in ("json_val", "json_ietf_val"):
        return json.loads(getattr(tv, kind))
    if kind == "decimal_val":
        return tv.decimal_val.digits / 10**tv.decimal_val.precision
    if kind is None:
        return None
    return getattr(tv, kind)


def leaves(path: Path, value: Any) -> Iterator[tuple[Path, Any]]:
    """Flatten a JSON container value into (leaf path, scalar). Lists are not expanded."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaves((*path, Elem(k.split(":", 1)[-1])), v)
    elif not isinstance(value, list):
        yield path, value


class Mapper:
    """Maps one device's notifications to events. Remembers the device's boot identity."""

    def __init__(self, profile: Profile, device_id: str, site_id: str, source: str = SOURCE):
        self.profile = profile
        self.device_id = device_id
        self.site_id = site_id
        self.source = source
        self.boot_id: str | None = None
        self.unknown: Counter[str] = Counter()
        self.invalid = 0

    def notification(self, n: gnmi_pb2.Notification, received: datetime) -> list[TelemetryEvent]:
        at = datetime.fromtimestamp(n.timestamp / 1e9, UTC) if n.timestamp else received
        flat: list[tuple[Path, Any]] = []
        for u in n.update:
            flat.extend(leaves(from_proto(n.prefix, u.path), decode(u.val)))
        boot = self.profile.boot
        for path, value in flat:  # boot identity first: it labels the other events
            if boot is not None and match(boot, path) is not None:
                self.boot_id = f"{self.device_id}-{value}"[:64]
        out = []
        for path, value in flat:
            if boot is not None and match(boot, path) is not None:
                continue
            event = self._event(path, value, at)
            if event is not None:
                out.append(event)
        return out

    def _event(self, path: Path, value: Any, at: datetime) -> TelemetryEvent | None:
        for rule in self.profile.metrics:
            captured = match(rule.pattern, path)
            if captured is None:
                continue
            v = rule.convert(value)
            if v is None:
                self.invalid += 1
                return None
            try:
                return TelemetryEvent(
                    source=self.source,
                    device_id=self.device_id,
                    site_id=self.site_id,
                    component_id=captured.get(rule.component_key) if rule.component_key else None,
                    event_time=at,
                    boot_id=self.boot_id,
                    metric_name=rule.metric,
                    metric_type=rule.mtype,
                    value=v,
                    unit=rule.unit,
                )
            except ValidationError:
                self.invalid += 1
                return None
        self.unknown["/" + "/".join(e.name for e in path)] += 1
        return None
