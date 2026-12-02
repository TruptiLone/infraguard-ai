"""Simulation engine: turns a topology plus scenarios into a stream of telemetry events.

Determinism: every device gets its own ``random.Random`` seeded from ``(seed, device_id)``.
The same seed always yields byte-identical output, and adding a device does not change the
random sequence of the others.
"""

from __future__ import annotations

import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from infraguard.schemas import MetricType, TelemetryEvent
from infraguard.simulator.scenarios import FaultKind, GroundTruth, Scenario
from infraguard.simulator.topology import Device, DeviceRole, Topology

SOURCE = "simulator"

_BASE_CPU = {DeviceRole.SPINE: 35.0, DeviceRole.LEAF: 25.0, DeviceRole.HOST: 15.0}
_LINK_BPS = {DeviceRole.SPINE: 40e9, DeviceRole.LEAF: 25e9, DeviceRole.HOST: 10e9}
_HEALTHY_RX_DBM = -2.5
_DEGRADED_DROP_DB = 8.0  # rx power lost by the end of an optical degradation window


@dataclass
class _DeviceState:
    rng: random.Random
    boot: int = 1
    counters: dict[tuple[str, str], int] = field(default_factory=dict)


class Simulator:
    def __init__(
        self,
        topology: Topology,
        *,
        seed: int = 42,
        start: datetime = datetime(2026, 1, 1, tzinfo=UTC),
        interval: timedelta = timedelta(seconds=10),
        scenarios: Sequence[Scenario] = (),
    ) -> None:
        if start.tzinfo is None:
            raise ValueError("start must be timezone-aware")
        if interval <= timedelta(0):
            raise ValueError("interval must be positive")
        for sc in scenarios:
            device = topology.device(sc.device_id)  # KeyError if unknown
            if sc.component_id is not None and sc.component_id not in device.interfaces:
                raise ValueError(f"{sc.device_id} has no interface {sc.component_id}")
        self.topology = topology
        self.seed = seed
        self.start = start
        self.interval = interval
        self.scenarios = tuple(scenarios)

    def time_at(self, step: int) -> datetime:
        return self.start + step * self.interval

    def ground_truth(self) -> list[GroundTruth]:
        return [
            GroundTruth(
                kind=sc.kind,
                device_id=sc.device_id,
                component_id=sc.component_id,
                start_time=self.time_at(sc.start_step),
                end_time=self.time_at(sc.end_step),
            )
            for sc in self.scenarios
        ]

    def steps(self, count: int) -> Iterator[tuple[int, list[TelemetryEvent]]]:
        """Yield ``(step, events)`` for each sampling interval; state carries across steps."""
        states = {
            d.device_id: _DeviceState(rng=random.Random(f"{self.seed}:{d.device_id}"))  # noqa: S311
            for d in self.topology.devices
        }
        for step in range(count):
            batch: list[TelemetryEvent] = []
            for device in self.topology.devices:
                batch.extend(self._device_step(device, states[device.device_id], step))
            yield step, batch

    def events(self, steps: int) -> Iterator[TelemetryEvent]:
        """Yield events for ``steps`` sampling intervals, in time order then device order."""
        for _, batch in self.steps(steps):
            yield from batch

    # -- internals ---------------------------------------------------------------------

    def _active(self, device_id: str, step: int, kind: FaultKind) -> list[Scenario]:
        return [
            s
            for s in self.scenarios
            if s.device_id == device_id and s.kind is kind and s.active(step)
        ]

    def _device_step(
        self, device: Device, state: _DeviceState, step: int
    ) -> Iterator[TelemetryEvent]:
        did = device.device_id
        if any(
            s.device_id == did and s.kind is FaultKind.REBOOT and s.end_step == step
            for s in self.scenarios
        ):
            state.boot += 1
            state.counters.clear()  # counters restart from zero after a reboot
        silent = self._active(did, step, FaultKind.DEVICE_SILENT) or self._active(
            did, step, FaultKind.REBOOT
        )
        rng = state.rng
        # Draw random numbers even while silent so the sequence after recovery is stable.
        cpu = _BASE_CPU[device.role] + rng.gauss(0, 3)
        temp = 42.0 + rng.gauss(0, 0.8)
        per_intf = [
            (intf, rng.uniform(0.2, 0.6), rng.random(), rng.gauss(0, 0.15))
            for intf in device.interfaces
        ]
        if silent:
            return

        ts = self.time_at(step)
        boot_id = f"{did}-boot{state.boot}"

        def ev(
            metric: str, mtype: MetricType, value: float, unit: str, comp: str | None = None
        ) -> TelemetryEvent:
            return TelemetryEvent(
                source=SOURCE,
                device_id=did,
                site_id=device.site_id,
                component_id=comp,
                event_time=ts,
                boot_id=boot_id,
                metric_name=metric,
                metric_type=mtype,
                value=value,
                unit=unit,
            )

        yield ev(
            "cpu_utilization", MetricType.GAUGE, round(min(max(cpu, 0.0), 100.0), 2), "percent"
        )
        yield ev("temperature", MetricType.GAUGE, round(temp, 2), "celsius")

        crc_bursts = {s.component_id for s in self._active(did, step, FaultKind.CRC_BURST)}
        degrading = {
            s.component_id: s for s in self._active(did, step, FaultKind.OPTICAL_DEGRADATION)
        }
        seconds = self.interval.total_seconds()

        for intf, util, crc_draw, rx_noise in per_intf:
            octets = state.counters.get((intf, "octets"), 0) + int(
                util * _LINK_BPS[device.role] / 8 * seconds
            )
            crc_add = 1 if crc_draw < 0.05 else 0
            if intf in crc_bursts:
                crc_add += 50 + int(crc_draw * 150)
            crc = state.counters.get((intf, "crc"), 0) + crc_add
            state.counters[(intf, "octets")] = octets
            state.counters[(intf, "crc")] = crc
            yield ev("interface_in_octets", MetricType.COUNTER, octets, "bytes", intf)
            yield ev("interface_crc_errors", MetricType.COUNTER, crc, "errors", intf)
            if device.has_optics:
                rx = _HEALTHY_RX_DBM + rx_noise
                if intf in degrading:
                    rx -= _DEGRADED_DROP_DB * degrading[intf].progress(step)
                yield ev("optical_rx_power", MetricType.GAUGE, round(rx, 3), "dBm", intf)
