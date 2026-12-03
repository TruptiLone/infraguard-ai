"""Activities: the steps of the workflows that touch the outside world (the database).

Activities may fail and be retried by Temporal, so each one is safe to repeat: reads are
reads, and the audit log only ever gains rows (a retried write can add a duplicate row,
which an auditor can see, but never loses one).
"""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from temporalio import activity

from infraguard.correlation import repository as corr_repo
from infraguard.workflows.contracts import AuditEntry, Evidence, Proposal, RetrainResult

ConnFactory = Callable[[], psycopg.Connection[Any]]


class IncidentActivities:
    def __init__(self, connect: ConnFactory) -> None:
        self.connect = connect

    @activity.defn(name="gather_evidence")
    def gather_evidence(self, incident_id: str) -> Evidence:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state, root_device, devices FROM incidents WHERE incident_id = %s",
                (incident_id,),
            ).fetchone()
            if row is None:
                return Evidence(incident_id, "missing")
            state, root, devices = row
            kinds = Counter(
                r[0]
                for r in conn.execute(
                    "SELECT kind FROM incident_alerts WHERE incident_id = %s", (incident_id,)
                ).fetchall()
            )
            health = dict(
                conn.execute(
                    "SELECT device_id, state FROM device_health WHERE device_id = ANY(%s)",
                    (list(devices),),
                ).fetchall()
            )
        return Evidence(incident_id, state, root, list(devices), dict(kinds), health)

    @activity.defn(name="propose_remediation")
    def propose_remediation(self, evidence: Evidence) -> Proposal:
        return propose(evidence)

    @activity.defn(name="apply_remediation")
    def apply_remediation(self, proposal: Proposal) -> None:
        # Dry run until M8 brings config access: record what would be done, change nothing.
        with self.connect() as conn:
            corr_repo.record_action(
                conn,
                proposal.incident_id,
                "workflow",
                "remediation_dry_run",
                {"action": proposal.action, "target": proposal.target},
            )

    @activity.defn(name="record_action")
    def record_action(self, entry: AuditEntry) -> None:
        with self.connect() as conn:
            corr_repo.record_action(
                conn, entry.incident_id, entry.actor, entry.action, entry.detail
            )


def propose(evidence: Evidence) -> Proposal:
    """A rule-based first proposal. M11's agents replace this with an investigation."""
    root = evidence.root_device or (evidence.devices[0] if evidence.devices else "unknown")
    kinds = evidence.alert_kinds
    if kinds.get("device_silent") or kinds.get("unreachable"):
        return Proposal(
            evidence.incident_id,
            "drain_device",
            root,
            f"{root} stopped reporting and its neighbours lost their ports to it",
        )
    if kinds.get("port_down"):
        return Proposal(
            evidence.incident_id, "check_link", root, "ports went down on both ends of a link"
        )
    if any(k.endswith("errors") for k in kinds):
        return Proposal(
            evidence.incident_id, "replace_optic", root, "error counters rising on a link"
        )
    return Proposal(evidence.incident_id, "investigate", root, "no rule matched the alerts")


@activity.defn(name="retrain_model")
def retrain_model(report_path: str) -> RetrainResult:
    """Run the M5 trainer; its MLflow run and registered version are the real output."""
    activity.heartbeat("training")
    out = Path(report_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as fh:
        proc = subprocess.run(
            [sys.executable, "-m", "infraguard.ml.train"],
            stdout=fh,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        return RetrainResult(False, report_path, proc.stderr[-2000:])
    return RetrainResult(True, report_path)
