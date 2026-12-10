"""AgenticOps against real services: TimescaleDB, the real API and lab gNMI devices (M11).

The self-defending path end to end, with only the model scripted: someone enables telnet on
leaf-01, the security service opens high findings and asks for investigations, the crew reads
the real API with a read-only key, the fix proposer asks for ``restore_baseline``, the
guardrails allow it, and the dry run records a plan that would restore exactly the baseline.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from infraguard.agents import audit
from infraguard.agents.crew import ROLES, SPECIALISTS
from infraguard.agents.model import ScriptedModel
from infraguard.agents.reader import InfraGuardReader
from infraguard.api.app import create_app
from infraguard.api.auth import hash_key
from infraguard.common.db import make_pool
from infraguard.common.settings import Settings
from infraguard.security import repository as repo
from infraguard.security.canonical import canonical
from infraguard.security.defense import SetOp, apply_plan
from infraguard.security.service import SecurityService
from infraguard.workflows.agent_activities import AgentActivities
from infraguard.workflows.contracts import (
    AgentAuditEntry,
    ExecuteInput,
    ProposeInput,
    SpecialistInput,
)
from tests.agent_script import call, msg, submit
from tests.integration import API_KEY, API_KEY_ENTRY
from tests.integration.test_security_service import LabThread

pytestmark = pytest.mark.integration

WRITE_KEY = "ig_approver_not-a-real-key"


@pytest.fixture
def lab() -> Iterator[LabThread]:
    lab = LabThread()
    yield lab
    lab.close()


@pytest.fixture
def agent_settings(migrated: Settings) -> Settings:
    # An approver needs to read what they approve, so their key has both scopes.
    approver = {"name": "trupti", "hash": hash_key(WRITE_KEY), "scopes": ["read", "write"]}
    keys = [API_KEY_ENTRY, approver]
    return Settings(**(migrated.model_dump() | {"api_keys": keys}))


def script(finding_id: str) -> dict[str, list[dict[str, Any]]]:
    return {
        "config_security_checker": [
            msg(
                call("security_findings", device_id="leaf-01"),
                call("device_config_status", device_id="leaf-01"),
            ),
            submit(
                summary="leaf-01 enabled telnet outside an approved change.",
                config_changed=True,
                devices=["leaf-01"],
                relevant_findings=[finding_id],
                risk="high",
            ),
        ],
        "root_cause_investigator": [
            submit(
                summary="A configuration change, not a hardware fault.",
                fault_kind="config_change",
                root_device="leaf-01",
                peer_device=None,
                confidence="medium",
                evidence=["unapproved_change finding on leaf-01"],
            )
        ],
        "telemetry_analyst": [
            msg(call("fleet_health")),
            submit(summary="No health data for leaf-01 yet.", observations=[], data_gaps=["x"]),
        ],
        "fix_proposer": [
            submit(
                action="restore_baseline",
                target="leaf-01",
                rationale="Telnet was enabled without approval; the baseline has it off.",
                risk="low",
                rollback="re-apply the current snapshot from config_snapshots",
            )
        ],
    }


class PerRoleModel:
    """Hands each agent its own scripted conversation."""

    def __init__(self, scripts: dict[str, list[dict[str, Any]]]) -> None:
        self.models = {role: ScriptedModel(s) for role, s in scripts.items()}

    def respond(self, *, system: str, messages: Any, tools: Any) -> Any:
        role = next(r for r in self.models if ROLES[r].system == system)
        return self.models[role].respond(system=system, messages=messages, tools=tools)


def test_self_defending_config_end_to_end(
    conn: psycopg.Connection[Any], agent_settings: Settings, lab: LabThread
) -> None:
    started: list[str] = []
    svc = SecurityService(conn, lab.targets(), on_new_finding=started.append)
    svc.run_once()
    for d in ("spine-01", "leaf-01", "leaf-02"):
        latest = repo.latest_snapshot(conn, d)
        assert latest is not None
        repo.approve(conn, d, latest[1], "trupti")
    assert started == []  # "no baseline" is info: it starts nothing

    lab.devices["leaf-01"].set_config("/system/telnet-server/config/enable", True)
    svc.run_once()
    assert len(started) == 2  # unapproved change + telnet policy violation, both high
    svc.run_once()
    assert len(started) == 2  # still open: not started again
    finding = conn.execute(
        "SELECT finding_id FROM security_findings WHERE kind = 'unapproved_change'"
    ).fetchone()[0]
    assert finding in started

    app = create_app(agent_settings, make_pool)
    with TestClient(app) as http:
        reader = lambda: InfraGuardReader(http, API_KEY)  # noqa: E731
        model = PerRoleModel(script(finding))
        acts = AgentActivities(
            lambda: psycopg.connect(agent_settings.database_url, password="test", autocommit=True),
            reader,
            lambda: model,
        )
        run_id = f"agent-finding-{finding}-{uuid.uuid4().hex[:6]}"
        subject = acts.gather_subject("finding", finding)
        assert (subject.state, subject.devices) == ("open", ["leaf-01"])
        results = [acts.run_specialist(SpecialistInput(run_id, r, subject)) for r in SPECIALISTS]
        assert {r.status for r in results} == {"submitted"}
        proposal = acts.propose_fix(ProposeInput(run_id, subject, results))
        assert (proposal.action, proposal.target, proposal.source) == (
            "restore_baseline",
            "leaf-01",
            "agents",
        )
        assert proposal.violations == []
        acts.record(AgentAuditEntry(run_id, "workflow", "approved", {"approver": "trupti"}))
        assert acts.execute_action(ExecuteInput(run_id, proposal, "trupti")) == "restore_dry_run"

        rows = audit.read(conn, run_id)
        assert audit.verify(rows) is None
        dry = rows[-1].detail
        assert dry["operations"] == [
            {"op": "replace", "path": "/system/telnet-server/config/enable", "value": False}
        ]
        current = repo.latest_snapshot(conn, "leaf-01")
        base_hash = repo.baselines(conn)["leaf-01"]
        base = repo.snapshot_by_hash(conn, "leaf-01", base_hash)
        assert current is not None
        assert base is not None
        ops = [SetOp(o["op"], o["path"], o.get("value")) for o in dry["operations"]]
        assert apply_plan(current[2], ops) == canonical(base)
        # The agents only ever read.
        actors = {r.actor for r in rows}
        assert {"agent:config_security_checker", "agent:fix_proposer", "workflow"} <= actors

        # The audit trail through the API, chain verified on read.
        body = http.get(f"/api/v1/agent-runs/{run_id}/audit", headers={"X-API-Key": API_KEY})
        assert body.status_code == 200
        assert body.json()["chain_intact"] is True
        assert (
            http.get(
                "/api/v1/agent-runs/agent-finding-nope/audit", headers={"X-API-Key": API_KEY}
            ).status_code
            == 404
        )

    # The database itself refuses to rewrite history.
    for sql in (
        "UPDATE agent_audit SET actor = 'someone else'",
        "DELETE FROM agent_audit",
        "TRUNCATE agent_audit",
    ):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(sql)


def test_decisions_need_the_write_scope_and_record_the_key_name(agent_settings: Settings) -> None:
    sent: list[tuple[str, bool, str, str]] = []

    async def sender(run_id: str, approved: bool, approver: str, note: str) -> None:
        if run_id.endswith("missing"):
            raise LookupError(run_id)
        sent.append((run_id, approved, approver, note))

    url = "/api/v1/agent-runs/agent-finding-sec-1/decision"
    with TestClient(create_app(agent_settings, make_pool, send_decision=sender)) as http:
        read = http.post(url, json={"approved": True}, headers={"X-API-Key": API_KEY})
        assert read.status_code == 403
        ok = http.post(
            url,
            json={"approved": True, "note": "looks right"},
            headers={"X-API-Key": WRITE_KEY},
        )
        assert ok.status_code == 202
        assert ok.json() == {
            "run_id": "agent-finding-sec-1",
            "approved": True,
            "approver": "trupti",
        }
        missing = http.post(
            "/api/v1/agent-runs/agent-finding-missing/decision",
            json={"approved": False},
            headers={"X-API-Key": WRITE_KEY},
        )
        assert missing.status_code == 404
        bad = http.post(
            "/api/v1/agent-runs/not-an-agent-run/decision",
            json={"approved": True},
            headers={"X-API-Key": WRITE_KEY},
        )
        assert bad.status_code == 422
    assert sent == [("agent-finding-sec-1", True, "trupti", "looks right")]
    with TestClient(create_app(agent_settings, make_pool)) as http:
        off = http.post(url, json={"approved": True}, headers={"X-API-Key": WRITE_KEY})
        assert off.status_code == 503


def test_without_a_model_the_crew_falls_back_to_rules(
    conn: psycopg.Connection[Any], agent_settings: Settings
) -> None:
    conn.execute(
        "INSERT INTO incidents (incident_id, state, root_device, first_seen, last_seen, devices, "
        "alert_count) VALUES ('inc-rules', 'open', 'leaf-01', now(), now(), "
        "ARRAY['leaf-01','spine-01'], 2)"
    )
    conn.execute(
        "INSERT INTO incident_alerts (incident_id, alert_id, device_id, component_id, kind, at) "
        "VALUES ('inc-rules', 'a1', 'leaf-01', 'Ethernet1', 'port_down', now()), "
        "('inc-rules', 'a2', 'spine-01', 'Ethernet3', 'port_down', now())"
    )
    acts = AgentActivities(
        lambda: psycopg.connect(agent_settings.database_url, password="test", autocommit=True),
        lambda: InfraGuardReader.connect("http://unused", ""),
        lambda: None,
    )
    subject = acts.gather_subject("incident", "inc-rules")
    assert subject.context["alert_kinds"] == {"port_down": 2}
    results = [
        acts.run_specialist(SpecialistInput("agent-incident-inc-rules", r, subject))
        for r in SPECIALISTS
    ]
    assert {r.status for r in results} == {"unavailable"}
    p = acts.propose_fix(ProposeInput("agent-incident-inc-rules", subject, results))
    assert (p.action, p.target, p.source) == ("check_link", "leaf-01", "rules")
