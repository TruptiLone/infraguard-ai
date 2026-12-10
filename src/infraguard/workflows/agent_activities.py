"""Activities of the agent investigation workflow: gather, run a specialist, propose, act.

Each specialist is its own activity, so Temporal runs the three in parallel, retries one that
failed without re-running the others, and records each report in the workflow's history.
Everything an agent does is appended to the hash-chained audit log as it happens (ADR-022).

If the model cannot be used (no API key configured, budget used up, the API down), the
workflow still gets a proposal: the M7 rules, marked ``source="rules"``. Losing the agents
costs explanation quality, never the ability to respond.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from typing import Any

import psycopg
from temporalio import activity

from infraguard.agents import audit
from infraguard.agents.crew import FIX, ROLES, fix_task, task_for
from infraguard.agents.guardrails import ACTIONS, check
from infraguard.agents.loop import AgentSpec, Budget, run_agent
from infraguard.agents.model import ModelClient
from infraguard.agents.reader import InfraGuardReader
from infraguard.agents.tools import READ_TOOLS
from infraguard.security import repository as sec_repo
from infraguard.security.defense import restore_plan
from infraguard.workflows.activities import propose
from infraguard.workflows.contracts import (
    AgentAuditEntry,
    CrewProposal,
    Evidence,
    ExecuteInput,
    ProposeInput,
    SpecialistInput,
    SpecialistResult,
    Subject,
)

log = logging.getLogger(__name__)

ConnFactory = Callable[[], psycopg.Connection[Any]]
ModelFactory = Callable[[], ModelClient | None]
ReaderFactory = Callable[[], InfraGuardReader]


def spec(role: str) -> AgentSpec:
    r = ROLES[role]
    return AgentSpec(r.name, r.system, r.tools, r.report)


def gather(conn: psycopg.Connection[Any], kind: str, subject_id: str) -> Subject:
    if kind == "incident":
        row = conn.execute(
            "SELECT state, root_device, devices, first_seen, last_seen FROM incidents "
            "WHERE incident_id = %s",
            (subject_id,),
        ).fetchone()
        if row is None:
            return Subject(kind, subject_id, "missing")
        state, root, devices, first, last = row
        kinds = Counter(
            r[0]
            for r in conn.execute(
                "SELECT kind FROM incident_alerts WHERE incident_id = %s", (subject_id,)
            ).fetchall()
        )
        health = dict(
            conn.execute(
                "SELECT device_id, state FROM device_health WHERE device_id = ANY(%s)",
                (list(devices),),
            ).fetchall()
        )
        context = {
            "root_device_by_correlator": root,
            "devices": list(devices),
            "alert_kinds": dict(kinds),
            "first_seen": first,
            "last_seen": last,
        }
        return Subject(kind, subject_id, state, list(devices), context, health)
    row = conn.execute(
        "SELECT device_id, kind, rule, severity, state, summary, first_seen FROM "
        "security_findings WHERE finding_id = %s",
        (subject_id,),
    ).fetchone()
    if row is None:
        return Subject(kind, subject_id, "missing")
    device, fkind, rule, severity, state, summary, first = row
    health = dict(
        conn.execute(
            "SELECT device_id, state FROM device_health WHERE device_id = %s", (device,)
        ).fetchall()
    )
    context = {
        "device_id": device,
        "finding_kind": fkind,
        "rule": rule,
        "severity": severity,
        "summary": summary,
        "first_seen": first,
    }
    return Subject(kind, subject_id, state, [device], context, health)


def rules_proposal(subject: Subject, reason: str) -> CrewProposal:
    """The M7 rule-based proposal, used when the agents could not produce one."""
    if subject.kind == "incident":
        ev = Evidence(
            subject.id,
            subject.state,
            subject.context.get("root_device_by_correlator"),
            subject.devices,
            subject.context.get("alert_kinds", {}),
            subject.health,
        )
        p = propose(ev)
        action, target, why = p.action, p.target, p.rationale
        if action not in ACTIONS:
            action = "investigate"
    else:
        action, target = "investigate", subject.devices[0] if subject.devices else ""
        why = f"security finding: {subject.context.get('summary', '')}"
    return CrewProposal(
        subject.kind,
        subject.id,
        action,
        target,
        why,
        rollback="see the runbook for this action",
        proposed_action=action,
        source="rules",
        violations=[reason],
    )


class AgentActivities:
    def __init__(
        self,
        connect: ConnFactory,
        reader: ReaderFactory,
        model: ModelFactory,
        budget: Budget = Budget(),  # noqa: B008 - frozen dataclass
    ) -> None:
        self.connect = connect
        self.reader = reader
        self.model = model
        self.budget = budget

    def _event_writer(self, run_id: str, actor: str) -> Callable[[str, dict[str, Any]], None]:
        def write(action: str, detail: dict[str, Any]) -> None:
            with self.connect() as conn:
                audit.append(conn, run_id, actor, action, detail)
            if activity.in_activity():
                activity.heartbeat(action)  # proves the agent is alive between model calls

        return write

    @activity.defn(name="agent_gather_subject")
    def gather_subject(self, kind: str, subject_id: str) -> Subject:
        with self.connect() as conn:
            return gather(conn, kind, subject_id)

    @activity.defn(name="agent_audit")
    def record(self, entry: AgentAuditEntry) -> str:
        with self.connect() as conn:
            return audit.append(conn, entry.run_id, entry.actor, entry.action, entry.detail)

    @activity.defn(name="run_specialist")
    def run_specialist(self, inp: SpecialistInput) -> SpecialistResult:
        model = self.model()
        if model is None:
            return SpecialistResult(inp.role, "unavailable", error="no model configured")
        subject = inp.subject
        with self.reader() as reader:
            run = run_agent(
                spec(inp.role),
                task_for(subject.kind, subject.id, subject.context),
                model,
                reader,
                READ_TOOLS,
                self.budget,
                self._event_writer(inp.run_id, f"agent:{inp.role}"),
            )
        return SpecialistResult(
            inp.role,
            run.status,
            run.report,
            sorted(run.observed),
            run.tokens,
            run.tool_calls,
            run.refused_tools,
            run.error,
        )

    @activity.defn(name="propose_fix")
    def propose_fix(self, inp: ProposeInput) -> CrewProposal:
        subject = inp.subject
        reports = {r.role: r.report for r in inp.results if r.report is not None}
        if not reports:
            return rules_proposal(subject, "no specialist report: fell back to the M7 rules")
        model = self.model()
        if model is None:
            return rules_proposal(subject, "no model configured: fell back to the M7 rules")
        run = run_agent(
            spec(FIX.name),
            fix_task(subject.kind, subject.id, reports),
            model,
            None,  # the fix proposer reads nothing; it only weighs the reports
            READ_TOOLS,
            self.budget,
            self._event_writer(inp.run_id, f"agent:{FIX.name}"),
        )
        if run.report is None:
            return rules_proposal(subject, f"fix proposer {run.status}: fell back to the M7 rules")
        known = set(subject.devices)
        for r in inp.results:
            known.update(r.observed)
        c = check(run.report, reports, known)
        return CrewProposal(
            subject.kind,
            subject.id,
            c.action,
            c.target,
            c.rationale,
            c.risk,
            c.rollback,
            c.proposed_action,
            "agents",
            c.automated,
            c.violations,
            c.ungrounded,
        )

    @activity.defn(name="execute_action")
    def execute_action(self, inp: ExecuteInput) -> str:
        """Carry out an approved action. Only ``restore_baseline`` is automated, as a dry run."""
        p = inp.proposal
        with self.connect() as conn:
            if p.action != "restore_baseline":
                audit.append(
                    conn,
                    inp.run_id,
                    "workflow",
                    "handed_to_runbook",
                    {"action": p.action, "target": p.target, "approver": inp.approver},
                )
                return "handed_to_runbook"
            latest = sec_repo.latest_snapshot(conn, p.target)
            base_hash = sec_repo.baselines(conn).get(p.target)
            base = sec_repo.snapshot_by_hash(conn, p.target, base_hash) if base_hash else None
            if latest is None or base is None:
                audit.append(
                    conn,
                    inp.run_id,
                    "workflow",
                    "restore_not_possible",
                    {"target": p.target, "reason": "no baseline or no snapshot"},
                )
                return "restore_not_possible"
            ops = restore_plan(base, latest[2])
            audit.append(
                conn,
                inp.run_id,
                "workflow",
                "restore_dry_run",
                {
                    "target": p.target,
                    "baseline_hash": base_hash,
                    "current_hash": latest[1],
                    "approver": inp.approver,
                    "operations": [op.public() for op in ops[:100]],
                    "operation_count": len(ops),
                },
            )
        return "restore_dry_run"
