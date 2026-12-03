"""Health evaluation against a real TimescaleDB: signals, states, transitions and the API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from infraguard.api.app import create_app
from infraguard.common.db import make_pool
from infraguard.common.settings import Settings
from infraguard.health.service import HealthService
from infraguard.health.state import HealthConfig, HealthState
from infraguard.ingest.repository import write_batch
from infraguard.schemas import MetricType, TelemetryEvent
from infraguard.simulator import FaultKind, Scenario, Simulator, build_leaf_spine
from tests.integration import API_HEADERS

pytestmark = pytest.mark.integration

T0 = datetime(2026, 1, 1, tzinfo=UTC)
S = timedelta(seconds=1)
NOW = T0 + 115 * S


def oper_up(device: str, intf: str, at: datetime, up: bool) -> TelemetryEvent:
    return TelemetryEvent(
        source="test",
        device_id=device,
        site_id="site-a",
        component_id=intf,
        event_time=at,
        metric_name="interface_oper_up",
        metric_type=MetricType.GAUGE,
        value=1.0 if up else 0.0,
        unit="bool",
    )


@pytest.fixture
def fleet(conn: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    sim = Simulator(
        build_leaf_spine(),
        start=T0,
        scenarios=[
            Scenario(FaultKind.DEVICE_SILENT, "leaf-04", 3, 12),  # last sample at +20 s
            Scenario(FaultKind.CRC_BURST, "leaf-02", 6, 12, component_id="Ethernet1"),
            Scenario(FaultKind.REBOOT, "host-01", 8, 10),  # back with a new boot_id at +100 s
        ],
    )
    write_batch(conn, list(sim.events(12)))  # samples at T0 .. T0+110 s
    write_batch(
        conn,
        [
            oper_up("spine-01", "Ethernet1", T0 + 50 * S, up=True),
            oper_up("spine-01", "Ethernet1", T0 + 110 * S, up=False),  # went down: fault
            oper_up("spine-02", "Ethernet9", T0 + 50 * S, up=False),  # never up: not a fault
            oper_up("spine-02", "Ethernet9", T0 + 110 * S, up=False),
        ],
    )
    return conn


def states(conn: psycopg.Connection[Any]) -> dict[str, str]:
    return dict(conn.execute("SELECT device_id, state FROM device_health").fetchall())


def test_rules_map_signals_to_states(fleet: psycopg.Connection[Any]) -> None:
    result = HealthService(fleet, HealthConfig(), wall_clock=lambda: NOW).evaluate_once()

    got = states(fleet)
    assert got["leaf-04"] == "unknown"
    assert got["spine-01"] == "fault_detected"
    assert got["leaf-02"] == "degraded"
    assert got["host-01"] == "degraded"
    for d in ("spine-02", "leaf-01", "host-02", "leaf-03"):
        assert got[d] == "healthy", d
    assert result.transitions == 10  # first evaluation: one transition per device
    assert result.states[HealthState.HEALTHY] == 6

    reasons = fleet.execute(
        "SELECT reasons FROM device_health WHERE device_id = 'spine-01'"
    ).fetchone()
    assert reasons is not None
    assert reasons[0] == ["Ethernet1 went down"]


def test_re_evaluating_unchanged_data_records_no_new_transitions(
    fleet: psycopg.Connection[Any],
) -> None:
    svc = HealthService(fleet, HealthConfig(), wall_clock=lambda: NOW)
    svc.evaluate_once()
    assert svc.evaluate_once().transitions == 0
    count = fleet.execute("SELECT count(*) FROM device_health_transitions").fetchone()
    assert count == (10,)


def test_data_clock_uses_newest_event_for_replays(fleet: psycopg.Connection[Any]) -> None:
    far_future = T0 + timedelta(days=3000)
    result = HealthService(
        fleet, HealthConfig(), clock_mode="data", wall_clock=lambda: far_future
    ).evaluate_once()
    assert result.now == T0 + 110 * S
    assert states(fleet)["leaf-04"] == "unknown"  # silent for 90 s of data time
    assert states(fleet)["leaf-01"] == "healthy"  # a wall clock would call everything stale


def test_recovery_after_fault_clears(fleet: psycopg.Connection[Any]) -> None:
    clock = [NOW]
    svc = HealthService(fleet, HealthConfig(), wall_clock=lambda: clock[0])
    svc.evaluate_once()
    write_batch(fleet, [oper_up("spine-01", "Ethernet1", NOW + 5 * S, up=True)])
    seen = []
    for i in range(1, 4):
        clock[0] = NOW + i * 10 * S
        # keep spine-01 fresh so only the recovery logic is under test
        write_batch(fleet, [oper_up("spine-01", "Ethernet1", clock[0], up=True)])
        svc.evaluate_once()
        seen.append(states(fleet)["spine-01"])
    assert seen == ["fault_detected", "fault_detected", "healthy"]


def test_health_api(fleet: psycopg.Connection[Any], migrated: Settings) -> None:
    HealthService(fleet, HealthConfig(), wall_clock=lambda: NOW).evaluate_once()
    app = create_app(migrated, make_pool, clock=lambda: NOW)
    with TestClient(app, headers=API_HEADERS) as client:
        body = client.get("/api/v1/health").json()
        assert body["counts"] == {"fault_detected": 1, "degraded": 2, "unknown": 1, "healthy": 6}
        assert body["attention"][0]["device_id"] == "spine-01"

        one = client.get("/api/v1/devices/spine-01/health").json()
        assert one["state"] == "fault_detected"
        assert one["transitions"][0]["to_state"] == "fault_detected"
        assert client.get("/api/v1/devices/nope/health").status_code == 404

        devices = client.get("/api/v1/devices").json()["items"]
        assert {d["device_id"]: d["health"] for d in devices}["leaf-04"] == "unknown"

        metrics = client.get("/metrics").text
        assert 'route="/api/v1/devices/{device_id}/health"' in metrics
        assert "spine-01" not in metrics  # no per-device labels
