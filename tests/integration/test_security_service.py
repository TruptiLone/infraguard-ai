"""Configuration security end to end: lab devices over gNMI, TimescaleDB, the API (M8)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import grpc
import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from infraguard.api.app import create_app
from infraguard.common.db import make_pool
from infraguard.common.settings import Settings
from infraguard.gnmi.collector import TargetState, TargetStatus
from infraguard.gnmi.labdevice import LabDevice, serve
from infraguard.gnmi.repository import save_status
from infraguard.gnmi.target import Target
from infraguard.security import repository as repo
from infraguard.security.service import SecurityService
from tests.integration import API_HEADERS

pytestmark = pytest.mark.integration

DEVICES = ["spine-01", "leaf-01", "leaf-02"]


class LabThread:
    """Lab gNMI devices served from their own event loop, as real devices would be."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.devices = {d: LabDevice(d, ["Ethernet1", "Ethernet2"], password="pw") for d in DEVICES}
        self.servers: dict[str, grpc.aio.Server] = {}
        self.ports: dict[str, int] = {}
        for d in DEVICES:
            self.start(d)

    def _run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def start(self, d: str) -> None:
        self.servers[d], self.ports[d] = self._run(serve(self.devices[d], self.ports.get(d, 0)))

    def stop(self, d: str) -> None:
        self._run(self.servers.pop(d).stop(0))

    def targets(self) -> list[Target]:
        return [Target(d, f"127.0.0.1:{self.ports[d]}", password=SecretStr("pw")) for d in DEVICES]

    def close(self) -> None:
        for d in list(self.servers):
            self.stop(d)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


@pytest.fixture
def lab() -> Iterator[LabThread]:
    lab = LabThread()
    yield lab
    lab.close()


def open_findings(conn: psycopg.Connection[Any]) -> set[tuple[str, str, str]]:
    rows = conn.execute(
        "SELECT device_id, kind, rule FROM security_findings WHERE state = 'open'"
    ).fetchall()
    return {(r[0], r[1], r[2]) for r in rows}


def test_baseline_drift_policy_and_unreachable(
    conn: psycopg.Connection[Any], migrated: Settings, lab: LabThread
) -> None:
    clock = [datetime(2026, 12, 3, 10, tzinfo=UTC)]
    svc = SecurityService(conn, lab.targets(), clock=lambda: clock[0])

    # First look: three snapshots, no baselines yet, the hardened config passes every rule.
    r = svc.run_once()
    assert r.snapshots_taken == 3
    assert open_findings(conn) == {(d, "no_baseline", "baseline") for d in DEVICES}
    for d in DEVICES:
        latest = repo.latest_snapshot(conn, d)
        assert latest is not None
        repo.approve(conn, d, latest[1], "trupti")

    clock[0] += timedelta(minutes=5)
    r = svc.run_once()
    assert (r.snapshots_taken, r.resolved) == (0, 3)  # unchanged: nothing stored twice
    assert open_findings(conn) == set()

    # Someone enables telnet on leaf-01 behind our back.
    lab.devices["leaf-01"].set_config("/system/telnet-server/config/enable", True)
    clock[0] += timedelta(minutes=5)
    r = svc.run_once()
    assert r.snapshots_taken == 1
    assert open_findings(conn) == {
        ("leaf-01", "unapproved_change", "baseline"),
        ("leaf-01", "policy_violation", "telnet_enabled"),
    }
    (detail,) = conn.execute(
        "SELECT detail FROM security_findings WHERE kind = 'unapproved_change'"
    ).fetchone()
    assert [c["path"] for c in detail["changes"]] == ["/system/telnet-server/config/enable"]

    # leaf-01 becomes unreachable: its findings stay open (we cannot know), plus one more.
    lab.stop("leaf-01")
    clock[0] += timedelta(minutes=5)
    r = svc.run_once()
    assert r.unreachable == ["leaf-01"]
    assert ("leaf-01", "config_unreachable", "get_config") in open_findings(conn)
    assert ("leaf-01", "unapproved_change", "baseline") in open_findings(conn)

    # Back, and the change reverted: everything resolves; one more snapshot (back to baseline).
    lab.start("leaf-01")
    lab.devices["leaf-01"].set_config("/system/telnet-server/config/enable", False)
    clock[0] += timedelta(minutes=5)
    r = svc.run_once()
    assert r.snapshots_taken == 1
    assert open_findings(conn) == set()
    assert conn.execute("SELECT count(*) FROM config_snapshots").fetchone() == (5,)

    # The same change again reopens the same finding and counts it.
    lab.devices["leaf-01"].set_config("/system/telnet-server/config/enable", True)
    clock[0] += timedelta(minutes=5)
    svc.run_once()
    assert conn.execute(
        "SELECT occurrences FROM security_findings WHERE kind = 'unapproved_change'"
    ).fetchone() == (2,)

    with TestClient(create_app(migrated, make_pool), headers=API_HEADERS) as client:
        items = client.get("/api/v1/security/findings").json()["items"]
        assert [(i["device_id"], i["severity"]) for i in items] == [
            ("leaf-01", "high"),
            ("leaf-01", "high"),
        ]
        assert client.get("/api/v1/security/findings", params={"state": "bad"}).status_code == 422
        cfg = client.get("/api/v1/devices/leaf-01/config").json()
        assert cfg["matches_baseline"] is False
        assert cfg["approved_by"] == "trupti"
        assert cfg["changes"] == [
            {
                "path": "/system/telnet-server/config/enable",
                "kind": "changed",
                "old": False,
                "new": True,
            }
        ]
        assert client.get("/api/v1/devices/spine-01/config").json()["matches_baseline"] is True
        assert client.get("/api/v1/devices/nope/config").status_code == 404


def test_collector_status_becomes_findings(conn: psycopg.Connection[Any], lab: LabThread) -> None:
    now = datetime(2026, 12, 3, 10, tzinfo=UTC)
    m = timedelta(minutes=1)
    save_status(
        conn,
        [
            TargetStatus("spine-01", "x:1", TargetState.STREAMING, last_update=now - 10 * m / 60),
            TargetStatus(
                "leaf-01", "x:2", TargetState.BACKOFF, last_update=now - 5 * m, last_error="down"
            ),
            TargetStatus(
                "leaf-02",
                "x:3",
                TargetState.AUTH_FAILED,
                auth_failures=3,
                last_auth_failure=now - m,
            ),
        ],
    )
    svc = SecurityService(conn, [], clock=lambda: now, fleet_auth_threshold=2)
    svc.run_once()
    assert open_findings(conn) == {
        ("leaf-01", "stale_telemetry", "telemetry"),
        ("leaf-02", "stale_telemetry", "telemetry"),
        ("leaf-02", "collector_auth_rejected", "credentials"),
    }

    # A second device rejecting the credentials within minutes: one fleet-level finding.
    save_status(
        conn,
        [
            TargetStatus(
                "spine-01",
                "x:1",
                TargetState.BACKOFF,
                last_update=now,
                auth_failures=1,
                last_auth_failure=now - 2 * m,
            )
        ],
    )
    svc.run_once()
    assert ("fleet", "fleet_credential_rejections", "credentials") in open_findings(conn)
