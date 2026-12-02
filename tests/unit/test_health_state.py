from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from infraguard.health.state import (
    Assessment,
    DeviceHealth,
    HealthConfig,
    HealthState,
    Signals,
    advance,
    assess,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
CFG = HealthConfig()
S = timedelta(seconds=1)


def sig(**kw: object) -> Signals:
    base: dict[str, object] = {"device_id": "leaf-01", "last_seen": T0}
    base.update(kw)
    return Signals(**base)  # type: ignore[arg-type]


def test_never_seen_is_unknown_not_healthy() -> None:
    assert assess(sig(last_seen=None), T0, CFG).state is HealthState.UNKNOWN


def test_silence_beyond_heartbeat_is_unknown_even_with_old_faults() -> None:
    found = assess(sig(interfaces_went_down=("Eth1",)), T0 + 61 * S, CFG)
    assert found.state is HealthState.UNKNOWN
    assert found.reasons == ("no telemetry for 61 s",)


def test_exactly_at_heartbeat_timeout_is_still_fresh() -> None:
    assert assess(sig(), T0 + 60 * S, CFG).state is HealthState.HEALTHY


def test_interface_down_is_a_fault() -> None:
    found = assess(sig(interfaces_went_down=("Eth2", "Eth1")), T0, CFG)
    assert found.state is HealthState.FAULT_DETECTED
    assert found.reasons == ("Eth1 went down", "Eth2 went down")


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"error_rates": {"Eth1 crc_errors": 2.5}}, "Eth1 crc_errors rising (2.5/s)"),
        ({"rebooted": True}, "rebooted (new boot_id)"),
    ],
)
def test_errors_or_reboot_degrade(kw: dict[str, object], reason: str) -> None:
    found = assess(sig(**kw), T0, CFG)
    assert found.state is HealthState.DEGRADED
    assert found.reasons == (reason,)


@pytest.mark.parametrize("rate", [0.0, 0.1, 0.99])
def test_error_rate_below_threshold_is_healthy(rate: float) -> None:
    found = assess(sig(error_rates={"Eth1 crc_errors": rate}), T0, CFG)
    assert found.state is HealthState.HEALTHY


def test_fault_and_errors_keep_all_reasons_most_severe_state() -> None:
    found = assess(
        sig(interfaces_went_down=("Eth1",), error_rates={"Eth2 crc_errors": 1.0}), T0, CFG
    )
    assert found.state is HealthState.FAULT_DETECTED
    assert len(found.reasons) == 2


def health(state: HealthState, since: datetime = T0, streak: int = 0) -> DeviceHealth:
    return DeviceHealth("leaf-01", state, since, (), since, streak)


def ok() -> Assessment:
    return Assessment(HealthState.HEALTHY, ())


def test_first_evaluation_sets_state_and_since() -> None:
    new = advance(None, ok(), "leaf-01", T0, CFG)
    assert (new.state, new.since) == (HealthState.HEALTHY, T0)


def test_worse_state_is_entered_immediately() -> None:
    fault = Assessment(HealthState.FAULT_DETECTED, ("Eth1 went down",))
    new = advance(health(HealthState.HEALTHY), fault, "leaf-01", T0 + 10 * S, CFG)
    assert (new.state, new.since) == (HealthState.FAULT_DETECTED, T0 + 10 * S)


def test_staying_in_a_state_keeps_since() -> None:
    deg = Assessment(HealthState.DEGRADED, ("x",))
    new = advance(health(HealthState.DEGRADED), deg, "leaf-01", T0 + 10 * S, CFG)
    assert new.since == T0
    assert new.evaluated_at == T0 + 10 * S


def test_recovery_needs_consecutive_clean_evaluations() -> None:
    h = health(HealthState.FAULT_DETECTED)
    for i in range(1, CFG.recovery_evaluations):
        h = advance(h, ok(), "leaf-01", T0 + i * 10 * S, CFG)
        assert h.state is HealthState.FAULT_DETECTED
        assert h.clean_streak == i
    h = advance(h, ok(), "leaf-01", T0 + 30 * S, CFG)
    assert (h.state, h.since, h.clean_streak) == (HealthState.HEALTHY, T0 + 30 * S, 0)


def test_a_relapse_resets_the_recovery_streak() -> None:
    h = advance(health(HealthState.DEGRADED), ok(), "leaf-01", T0 + 10 * S, CFG)
    assert h.clean_streak == 1
    h = advance(h, Assessment(HealthState.DEGRADED, ("x",)), "leaf-01", T0 + 20 * S, CFG)
    assert (h.state, h.clean_streak, h.since) == (HealthState.DEGRADED, 0, T0)


def test_fault_can_improve_to_degraded_at_once() -> None:
    deg = Assessment(HealthState.DEGRADED, ("Eth1 crc_errors rising (1/s)",))
    h = advance(health(HealthState.FAULT_DETECTED), deg, "leaf-01", T0 + 10 * S, CFG)
    assert h.state is HealthState.DEGRADED


def test_unknown_to_reporting_again_has_no_hysteresis() -> None:
    h = advance(health(HealthState.UNKNOWN), ok(), "leaf-01", T0 + 10 * S, CFG)
    assert h.state is HealthState.HEALTHY


def test_going_silent_from_fault_is_unknown_immediately() -> None:
    silent = Assessment(HealthState.UNKNOWN, ("no telemetry for 90 s",))
    h = advance(health(HealthState.FAULT_DETECTED), silent, "leaf-01", T0 + 90 * S, CFG)
    assert h.state is HealthState.UNKNOWN
