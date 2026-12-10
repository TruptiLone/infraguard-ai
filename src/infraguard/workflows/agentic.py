"""AgentInvestigationWorkflow: gather -> three specialists in parallel -> proposal -> checks ->
human approval -> act -> verify (ADR-021).

It is the M7 incident workflow with the rule-based proposal replaced by a crew of agents, and
it also runs for high-severity security findings (self-defending configuration, ADR-023).
The guardrails do not depend on the model behaving well:

* the agents can only read (GET-only client, read-scope key);
* code checks the proposal (catalogue, grounding, preconditions) before a person sees it;
* nothing happens without an approval signal; silence means escalation, never "yes";
* every step lands in the hash-chained audit log, whose last hash the workflow returns, so
  even a deleted tail of the log can be noticed.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from infraguard.agents.crew import SPECIALISTS
    from infraguard.workflows.contracts import (
        AgentAuditEntry,
        AgentInput,
        CrewProposal,
        Decision,
        ExecuteInput,
        ProposeInput,
        SpecialistInput,
        SpecialistResult,
        Subject,
    )

DB_TIMEOUT = timedelta(seconds=30)
DB_RETRY = RetryPolicy(maximum_attempts=5, initial_interval=timedelta(seconds=2))
# Model calls cost money and can be slow: few attempts, a long overall limit, and a
# heartbeat after every step so a hung call is noticed within a minute.
AGENT_TIMEOUT = timedelta(minutes=10)
AGENT_HEARTBEAT = timedelta(minutes=2)
AGENT_RETRY = RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=10))


@workflow.defn
class AgentInvestigationWorkflow:
    def __init__(self) -> None:
        self._decision: Decision | None = None
        self._status = "started"
        self._head = ""
        self._proposal: CrewProposal | None = None

    @workflow.signal
    def decide(self, decision: Decision) -> None:
        if self._decision is None:  # the first decision counts
            self._decision = decision

    @workflow.query
    def status(self) -> str:
        return self._status

    @workflow.query
    def audit_head(self) -> str:
        return self._head

    @workflow.query
    def proposal(self) -> CrewProposal | None:
        return self._proposal

    async def _audit(self, run_id: str, action: str, **detail: object) -> None:
        self._head = await workflow.execute_activity(
            "agent_audit",
            AgentAuditEntry(run_id, "workflow", action, dict(detail)),
            result_type=str,
            start_to_close_timeout=DB_TIMEOUT,
            retry_policy=DB_RETRY,
        )

    async def _gather(self, inp: AgentInput) -> Subject:
        subject: Subject = await workflow.execute_activity(
            "agent_gather_subject",
            args=[inp.subject_kind, inp.subject_id],
            result_type=Subject,
            start_to_close_timeout=DB_TIMEOUT,
            retry_policy=DB_RETRY,
        )
        return subject

    @workflow.run
    async def run(self, inp: AgentInput) -> str:
        run_id = workflow.info().workflow_id
        if inp.subject_kind == "incident" and inp.settle_s > 0:
            self._status = "settling"
            await asyncio.sleep(inp.settle_s)

        subject = await self._gather(inp)
        if subject.state != "open":
            self._status = f"closed: {inp.subject_kind} {subject.state}"
            await self._audit(run_id, "closed_without_action", state=subject.state)
            return subject.state
        await self._audit(
            run_id, "started", kind=subject.kind, subject=subject.id, devices=subject.devices
        )

        self._status = "investigating"
        results: list[SpecialistResult] = list(
            await asyncio.gather(
                *(
                    workflow.execute_activity(
                        "run_specialist",
                        SpecialistInput(run_id, role, subject),
                        result_type=SpecialistResult,
                        start_to_close_timeout=AGENT_TIMEOUT,
                        heartbeat_timeout=AGENT_HEARTBEAT,
                        retry_policy=AGENT_RETRY,
                    )
                    for role in sorted(SPECIALISTS)
                )
            )
        )
        await self._audit(
            run_id,
            "specialists_done",
            results={r.role: {"status": r.status, "tokens": r.tokens} for r in results},
        )

        proposal: CrewProposal = await workflow.execute_activity(
            "propose_fix",
            ProposeInput(run_id, subject, results),
            result_type=CrewProposal,
            start_to_close_timeout=AGENT_TIMEOUT,
            heartbeat_timeout=AGENT_HEARTBEAT,
            retry_policy=AGENT_RETRY,
        )
        self._proposal = proposal
        await self._audit(run_id, "proposed", proposal=asdict(proposal))

        self._status = "awaiting_approval"
        try:
            await workflow.wait_condition(
                lambda: self._decision is not None,
                timeout=timedelta(seconds=inp.approval_timeout_s),
            )
        except TimeoutError:
            self._status = "escalated"
            await self._audit(run_id, "escalated", reason="no decision within the timeout")
            return "escalated"

        decision = self._decision
        assert decision is not None  # noqa: S101 - guaranteed by wait_condition
        if not decision.approved:
            self._status = "rejected"
            await self._audit(run_id, "rejected", approver=decision.approver, note=decision.note)
            return "rejected"
        await self._audit(run_id, "approved", approver=decision.approver, note=decision.note)
        if proposal.action == "investigate":
            self._status = "handed_to_person"
            return "handed_to_person"

        self._status = "acting"
        await workflow.execute_activity(
            "execute_action",
            ExecuteInput(run_id, proposal, decision.approver),
            result_type=str,
            start_to_close_timeout=DB_TIMEOUT,
            retry_policy=DB_RETRY,
        )

        self._status = "verifying"
        await asyncio.sleep(inp.verify_after_s)
        after = await self._gather(inp)
        if subject.kind == "incident":
            fixed = after.state == "resolved" or (
                bool(after.health) and all(s == "healthy" for s in after.health.values())
            )
        else:
            fixed = after.state == "resolved"
        outcome = "fixed" if fixed else "not_fixed"
        self._status = outcome
        await self._audit(run_id, "verified", outcome=outcome, state=after.state)
        return outcome
