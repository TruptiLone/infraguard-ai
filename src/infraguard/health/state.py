"""Device health rules and state machine. Pure Python: no database, no clock.

States, from least to most certain that something is wrong:

* ``unknown``        no telemetry within the heartbeat timeout (or never). Silence is not health.
* ``healthy``        recent telemetry and no rule fired.
* ``degraded``       the device works but something is off: error counters rising, a reboot.
* ``fault_detected`` a service-affecting fault: an interface that was up has gone down.

Worse states are entered immediately. Leaving ``degraded`` or ``fault_detected`` for
``healthy`` needs ``recovery_evaluations`` clean evaluations in a row (hysteresis), so a
flapping link does not flip the state on every evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum


class HealthState(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAULT_DETECTED = "fault_detected"


SEVERITY = {
    HealthState.HEALTHY: 0,
    HealthState.DEGRADED: 1,
    HealthState.FAULT_DETECTED: 2,
}


@dataclass(frozen=True, slots=True)
class HealthConfig:
    heartbeat_timeout: timedelta = timedelta(seconds=60)
    window: timedelta = timedelta(seconds=120)  # how far back rules look for fresh signals
    lookback: timedelta = timedelta(minutes=15)  # "was this interface up recently?"
    recovery_evaluations: int = 3
    # Errors per second on one interface that count as "rising". Healthy links still see
    # the odd CRC error, so any non-zero rate would flag most of a fleet. A lab starting
    # point to revisit with real data, not a vendor threshold.
    error_rate_threshold: float = 1.0


@dataclass(frozen=True, slots=True)
class Signals:
    """What the rules need to know about one device at one evaluation time."""

    device_id: str
    last_seen: datetime | None
    interfaces_went_down: tuple[str, ...] = ()  # up within lookback, down now
    error_rates: dict[str, float] = field(default_factory=dict)  # "Eth1 crc_errors" -> per s
    rebooted: bool = False  # a new boot_id within the window


@dataclass(frozen=True, slots=True)
class Assessment:
    state: HealthState
    reasons: tuple[str, ...]


def assess(signals: Signals, now: datetime, cfg: HealthConfig) -> Assessment:
    """Apply the rules to one device's signals. Most severe finding wins; all reasons kept."""
    if signals.last_seen is None:
        return Assessment(HealthState.UNKNOWN, ("no telemetry received yet",))
    age = now - signals.last_seen
    if age > cfg.heartbeat_timeout:
        return Assessment(HealthState.UNKNOWN, (f"no telemetry for {int(age.total_seconds())} s",))

    reasons: list[str] = []
    state = HealthState.HEALTHY
    if signals.interfaces_went_down:
        state = HealthState.FAULT_DETECTED
        reasons += [f"{i} went down" for i in sorted(signals.interfaces_went_down)]
    errors = {k: v for k, v in signals.error_rates.items() if v >= cfg.error_rate_threshold}
    if errors or signals.rebooted:
        if state is HealthState.HEALTHY:
            state = HealthState.DEGRADED
        reasons += [f"{k} rising ({v:.3g}/s)" for k, v in sorted(errors.items())]
        if signals.rebooted:
            reasons.append("rebooted (new boot_id)")
    return Assessment(state, tuple(reasons))


@dataclass(frozen=True, slots=True)
class DeviceHealth:
    device_id: str
    state: HealthState
    since: datetime  # when the device entered this state (evaluation clock)
    reasons: tuple[str, ...]
    evaluated_at: datetime
    clean_streak: int = 0  # consecutive healthy assessments while in a bad state


def advance(
    prev: DeviceHealth | None, found: Assessment, device_id: str, now: datetime, cfg: HealthConfig
) -> DeviceHealth:
    """One step of the state machine. Returns the new health; ``since`` changes on transitions."""
    if prev is None:
        return DeviceHealth(device_id, found.state, now, found.reasons, now)

    def move(state: HealthState, reasons: tuple[str, ...]) -> DeviceHealth:
        if state is prev.state:
            return replace(prev, reasons=reasons, evaluated_at=now, clean_streak=0)
        return DeviceHealth(device_id, state, now, reasons, now)

    if found.state is HealthState.UNKNOWN or prev.state is HealthState.UNKNOWN:
        return move(found.state, found.reasons)
    if SEVERITY[found.state] >= SEVERITY[prev.state]:
        return move(found.state, found.reasons)

    # Improving. Fault -> degraded is allowed at once (still not healthy); anything -> healthy
    # waits for a streak of clean evaluations.
    if found.state is not HealthState.HEALTHY:
        return move(found.state, found.reasons)
    streak = prev.clean_streak + 1
    if streak >= cfg.recovery_evaluations:
        return DeviceHealth(device_id, HealthState.HEALTHY, now, (), now)
    note = f"recovering ({streak}/{cfg.recovery_evaluations} clean evaluations)"
    return replace(prev, evaluated_at=now, clean_streak=streak, reasons=(note,))
