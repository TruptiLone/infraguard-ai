"""Fault scenarios injected into the simulation, and the ground truth they produce."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class FaultKind(StrEnum):
    CRC_BURST = "crc_burst"  # bad cable/optic: CRC error rate jumps on one interface
    OPTICAL_DEGRADATION = "optical_degradation"  # rx power drifts down gradually
    DEVICE_SILENT = "device_silent"  # device stops reporting (crash, partition, collector loss)
    REBOOT = "reboot"  # device restarts: counters reset, new boot_id


@dataclass(frozen=True, slots=True)
class Scenario:
    kind: FaultKind
    device_id: str
    start_step: int
    end_step: int  # exclusive
    component_id: str | None = None

    def __post_init__(self) -> None:
        if self.start_step < 0 or self.end_step <= self.start_step:
            raise ValueError("need 0 <= start_step < end_step")
        needs_component = self.kind in (FaultKind.CRC_BURST, FaultKind.OPTICAL_DEGRADATION)
        if needs_component and self.component_id is None:
            raise ValueError(f"{self.kind} needs a component_id (interface)")

    def active(self, step: int) -> bool:
        return self.start_step <= step < self.end_step

    def progress(self, step: int) -> float:
        """0.0 at start, approaching 1.0 at end; used for gradual faults."""
        return (step - self.start_step) / (self.end_step - self.start_step)


@dataclass(frozen=True, slots=True)
class GroundTruth:
    """A label: what really happened. Never fed to models as a feature."""

    kind: FaultKind
    device_id: str
    component_id: str | None
    start_time: datetime
    end_time: datetime
