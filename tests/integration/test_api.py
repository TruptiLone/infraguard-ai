from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from infraguard.api.app import create_app
from infraguard.common.db import make_pool
from infraguard.common.settings import Settings
from infraguard.ingest.repository import write_batch
from infraguard.simulator import Simulator, build_leaf_spine
from tests.integration import API_HEADERS

pytestmark = pytest.mark.integration

T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def client(migrated: Settings, conn: psycopg.Connection[Any]) -> Any:
    write_batch(conn, list(Simulator(build_leaf_spine(), start=T0).events(6)))  # 6 steps = 60 s
    app = create_app(migrated, make_pool, clock=lambda: T0 + timedelta(seconds=90))
    with TestClient(app, headers=API_HEADERS) as c:
        yield c


def test_health(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").status_code == 200


def test_devices_paginate(client: TestClient) -> None:
    first = client.get("/api/v1/devices", params={"limit": 4}).json()
    assert [d["device_id"] for d in first["items"]] == ["host-01", "host-02", "host-03", "host-04"]
    second = client.get(
        "/api/v1/devices", params={"limit": 100, "cursor": first["next_cursor"]}
    ).json()
    assert len(second["items"]) == 6
    assert second["next_cursor"] is None
    assert all(d["stale"] is False for d in second["items"])


def test_metrics_for_device(client: TestClient) -> None:
    r = client.get(
        "/api/v1/devices/leaf-01/metrics",
        params={
            "metric": "cpu_utilization",
            "start": T0.isoformat(),
            "end": (T0 + timedelta(minutes=5)).isoformat(),
        },
    )
    body = r.json()
    assert r.status_code == 200
    assert len(body["points"]) == 6
    assert body["truncated"] is False


def test_unknown_device_is_404(client: TestClient) -> None:
    assert client.get("/api/v1/devices/nope/metrics").status_code == 404


def test_range_too_wide_is_rejected(client: TestClient) -> None:
    r = client.get(
        "/api/v1/devices/leaf-01/metrics",
        params={"start": T0.isoformat(), "end": (T0 + timedelta(days=3)).isoformat()},
    )
    assert r.status_code == 422


def test_not_ready_until_the_schema_is_migrated(
    client: TestClient, conn: psycopg.Connection[Any]
) -> None:
    (head,) = conn.execute("SELECT version_num FROM alembic_version").fetchone()  # type: ignore[misc]
    conn.execute("UPDATE alembic_version SET version_num = 'older'")
    try:
        r = client.get("/health/ready")
        assert (r.status_code, r.json()["dependency"], r.json()["at"]) == (503, "schema", "older")
    finally:
        conn.execute("UPDATE alembic_version SET version_num = %s", (head,))
    assert client.get("/health/ready").status_code == 200
