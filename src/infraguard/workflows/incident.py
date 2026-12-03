"""IncidentResponseWorkflow: detect -> evidence -> proposal -> human approval -> fix -> verify.

Workflow code must be deterministic (Temporal replays it from its history after a crash), so
it does no I/O itself: every database read or write is an activity. Timers (``sleep``,
``wait_condition`` with a timeout) are durable: a worker restart does not reset them.

Guardrails (ADR-015): nothing changes without an explicit approval signal from a named
person; no decision within ``approval_timeout_s`` means escalation, never a default
"yes"; every step is written to the append-only ``incident_actions`` log. Remediation is a
dry run until config access exists (M8): it records what would be done.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from infraguard.workflows.contracts import (
        AuditEntry,
        Decision,
        Evidence,
        IncidentInput,
        Proposal,
    )

ACTIVITY_TIMEOUT = timedelta(seconds=30)
RETRY = RetryPolicy(maximum_attempts=5, initial_interval=timedelta(seconds=2))


@workflow.defn
class IncidentResponseWorkflow:
    def __init__(self) -> None:
        self._decision: Decision | None = None
        self._status = "started"

    @workflow.signal
    def decide(self, decision: Decision) -> None:
        if self._decision is None:  # the first decision counts; later ones are ignored
            self._decision = decision

    @workflow.query
    def status(self) -> str:
        return self._status

    async def _audit(self, incident_id: str, action: str, **detail: object) -> None:
        await workflow.execute_activity(
            "record_action",
            AuditEntry(incident_id, "workflow", action, dict(detail)),
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY,
        )

    @workflow.run
    async def run(self, inp: IncidentInput) -> str:
        iid = inp.incident_id
        self._status = "settling"
        await asyncio.sleep(inp.settle_s)

        evidence: Evidence = await workflow.execute_activity(
            "gather_evidence",
            iid,
            result_type=Evidence,
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY,
        )
        if evidence.state != "open":
            self._status = f"closed: incident {evidence.state}"
            await self._audit(iid, "closed_without_action", state=evidence.state)
            return evidence.state

        proposal: Proposal = await workflow.execute_activity(
            "propose_remediation",
            evidence,
            result_type=Proposal,
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY,
        )
        await self._audit(
            iid,
            "proposed",
            fix=proposal.action,
            target=proposal.target,
            rationale=proposal.rationale,
        )

        self._status = "awaiting_approval"
        try:
            await workflow.wait_condition(
                lambda: self._decision is not None,
                timeout=timedelta(seconds=inp.approval_timeout_s),
            )
        except TimeoutError:
            self._status = "escalated"
            await self._audit(iid, "escalated", reason="no decision within the approval timeout")
            return "escalated"

        decision = self._decision
        assert decision is not None  # noqa: S101 - guaranteed by wait_condition
        if not decision.approved:
            self._status = "rejected"
            await self._audit(iid, "rejected", approver=decision.approver, note=decision.note)
            return "rejected"

        self._status = "remediating"
        await self._audit(iid, "approved", approver=decision.approver, note=decision.note)
        await workflow.execute_activity(
            "apply_remediation",
            proposal,
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY,
        )

        self._status = "verifying"
        await asyncio.sleep(inp.verify_after_s)
        after: Evidence = await workflow.execute_activity(
            "gather_evidence",
            iid,
            result_type=Evidence,
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY,
        )
        # No health rows is not evidence of a fix: only "resolved" or all-healthy counts.
        fixed = after.state == "resolved" or (
            bool(after.health) and all(s == "healthy" for s in after.health.values())
        )
        outcome = "fixed" if fixed else "not_fixed"
        self._status = outcome
        await self._audit(iid, "verified", outcome=outcome, health=after.health)
        return outcome
