"""Correlation against a real TimescaleDB: transitions in, incidents out, idempotent re-runs,
merges across cycles, the workflow activities, and the incident API (M7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from infraguard.api.app import create_app
from infraguard.common.db import make_pool
from infraguard.common.settings import Settings
from infraguard.correlation.correlator import CorrelationConfig
from infraguard.correlation.model import Incident
from infraguard.correlation.service import CorrelationService
from infraguard.simulator import build_leaf_spine
from infraguard.topology import FabricGraph
from infraguard.workflows.activities import IncidentActivities
from infraguard.workflows.contracts import AuditEntry, Proposal
from tests.integration import API_HEADERS

pytestmark = pytest.mark.integration

T0 = datetime(2026, 1, 1, tzinfo=UTC)
S = timedelta(seconds=1)


def transition(
    conn: psycopg.Connection[Any], device: str, at: datetime, state: str, *reasons: str
) -> None:
    conn.execute(
        "INSERT INTO device_health_transitions (device_id, at, from_state, to_state, reasons) "
        "VALUES (%s, %s, 'healthy', %s, %s)",
        (device, at, state, list(reasons)),
    )


def incidents(conn: psycopg.Connection[Any]) -> dict[str, tuple[str, int, str | None]]:
    rows = conn.execute(
        "SELECT incident_id, state, alert_count, root_device FROM incidents"
    ).fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def test_service_builds_merges_and_resolves_incidents(
    conn: psycopg.Connection[Any], migrated: Settings
) -> None:
    graph = FabricGraph.from_topology(build_leaf_spine())
    clock = [T0 + 150 * S]
    started: list[str] = []

    def on_new(inc: Incident) -> None:
        started.append(inc.incident_id)
        raise RuntimeError("workflow engine down")  # must not break the cycle

    svc = CorrelationService(
        conn, graph, CorrelationConfig(), wall_clock=lambda: clock[0], on_new_incident=on_new
    )

    # Two links to spine-01 go down, 10 s apart: unrelated so far, so two incidents.
    transition(conn, "leaf-01", T0 + 100 * S, "fault_detected", "Ethernet1 went down")
    transition(conn, "spine-01", T0 + 108 * S, "fault_detected", "Ethernet1 went down")
    transition(conn, "leaf-02", T0 + 110 * S, "fault_detected", "Ethernet1 went down")
    transition(conn, "host-04", T0 + 120 * S, "degraded", "device cpu_util rising (95%)")
    transition(conn, "leaf-03", T0 + 125 * S, "healthy", "recovered")  # not a problem

    first = svc.run_once()
    assert (first.alerts, first.incidents, first.changed) == (4, 3, 3)
    assert sorted(started) == sorted(first.new_open)
    by_root = {v[2]: (k, v) for k, v in incidents(conn).items()}
    link_inc, (state, count, _) = by_root["leaf-01"]
    assert (state, count) == ("open", 2)
    young_inc = by_root["leaf-02"][0]

    # Nothing new: a re-run changes nothing and starts nothing.
    again = svc.run_once()
    assert (again.changed, again.new_open) == (0, [])

    # spine-01 goes silent: it touches both links, so the younger incident merges away.
    transition(conn, "spine-01", T0 + 170 * S, "unknown", "no telemetry for 75 s")
    clock[0] = T0 + 400 * S
    svc.run_once()
    rows = incidents(conn)
    assert rows[link_inc] == ("open", 4, "spine-01")
    assert rows[young_inc][0] == "merged"
    assert conn.execute(
        "SELECT count(*) FROM incident_alerts WHERE incident_id = %s", (young_inc,)
    ).fetchone() == (0,)
    assert conn.execute(
        "SELECT merged_into FROM incidents WHERE incident_id = %s", (young_inc,)
    ).fetchone() == (link_inc,)

    # Ten quiet minutes later everything is resolved.
    clock[0] = T0 + 2000 * S
    svc.run_once()
    assert {v[0] for k, v in incidents(conn).items() if k != young_inc} == {"resolved"}


def test_activities_and_incident_api(conn: psycopg.Connection[Any], migrated: Settings) -> None:
    graph = FabricGraph.from_topology(build_leaf_spine())
    transition(conn, "leaf-01", T0 + 100 * S, "fault_detected", "Ethernet1 went down")
    transition(conn, "spine-01", T0 + 105 * S, "fault_detected", "Ethernet1 went down")
    conn.execute(
        "INSERT INTO device_health (device_id, state, since, evaluated_at) VALUES "
        "('leaf-01', 'fault_detected', %s, %s), ('spine-01', 'healthy', %s, %s)",
        (T0, T0, T0, T0),
    )
    result = CorrelationService(
        conn, graph, CorrelationConfig(), wall_clock=lambda: T0 + 200 * S
    ).run_once()
    (iid,) = result.new_open

    acts = IncidentActivities(
        lambda: psycopg.connect(migrated.database_url, password="test", autocommit=True)
    )
    ev = acts.gather_evidence(iid)
    assert ev.state == "open"
    assert ev.alert_kinds == {"port_down": 2}
    assert ev.health == {"leaf-01": "fault_detected", "spine-01": "healthy"}
    assert acts.gather_evidence("inc-missing").state == "missing"

    proposal = acts.propose_remediation(ev)
    assert proposal == Proposal(iid, "check_link", ev.root_device or "", proposal.rationale)
    acts.record_action(AuditEntry(iid, "workflow", "proposed", {"fix": proposal.action}))
    acts.apply_remediation(proposal)

    app = create_app(migrated, make_pool)
    with TestClient(app, headers=API_HEADERS) as client:
        listed = client.get("/api/v1/incidents", params={"state": "open"}).json()["items"]
        assert [i["incident_id"] for i in listed] == [iid]
        assert client.get("/api/v1/incidents", params={"state": "resolved"}).json() == {"items": []}
        assert client.get("/api/v1/incidents", params={"state": "bogus"}).status_code == 422

        detail = client.get(f"/api/v1/incidents/{iid}").json()
        assert detail["alert_count"] == 2
        assert [a["device_id"] for a in detail["alerts"]] == ["leaf-01", "spine-01"]
        assert [(a["actor"], a["action"]) for a in detail["actions"]] == [
            ("workflow", "proposed"),
            ("workflow", "remediation_dry_run"),
        ]
        assert detail["actions"][1]["detail"] == {"action": "check_link", "target": proposal.target}
        assert client.get("/api/v1/incidents/inc-nope").status_code == 404
