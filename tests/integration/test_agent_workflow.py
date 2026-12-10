"""The agent investigation workflow on a real Temporal test server (M11, ADR-021).

Activities are fakes with the real names, as in the M7 test: what is under test is the
workflow's order of steps and its guardrails (three specialists, a proposal, nothing acted on
without approval, silence escalates). The real activities are tested against a database in
``test_agents_db.py``. Set ``INFRAGUARD_TEMPORAL_CLI`` to run on a local dev server.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from infraguard.workflows.agentic import AgentInvestigationWorkflow
from infraguard.workflows.client import agent_run_id, start_agent_workflow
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

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    cli = os.environ.get("INFRAGUARD_TEMPORAL_CLI")
    if cli:
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=cli) as e:
            yield e
    else:
        async with await WorkflowEnvironment.start_time_skipping() as e:
            yield e


@dataclass
class World:
    states: list[str] = field(default_factory=lambda: ["open", "resolved"])
    action: str = "restore_baseline"
    audit: list[str] = field(default_factory=list)
    specialists: list[str] = field(default_factory=list)
    executed: list[str] = field(default_factory=list)
    reads: int = 0

    def activities(self) -> list[object]:
        @activity.defn(name="agent_gather_subject")
        async def gather(kind: str, subject_id: str) -> Subject:
            state = self.states[min(self.reads, len(self.states) - 1)]
            self.reads += 1
            return Subject(kind, subject_id, state, ["leaf-01"], {"severity": "high"})

        @activity.defn(name="agent_audit")
        async def record(entry: AgentAuditEntry) -> str:
            self.audit.append(entry.action)
            return f"hash-{len(self.audit)}"

        @activity.defn(name="run_specialist")
        async def run_specialist(inp: SpecialistInput) -> SpecialistResult:
            self.specialists.append(inp.role)
            return SpecialistResult(inp.role, "submitted", {"summary": "s"}, ["leaf-01"], 10)

        @activity.defn(name="propose_fix")
        async def propose_fix(inp: ProposeInput) -> CrewProposal:
            assert len(inp.results) == 3
            return CrewProposal(
                inp.subject.kind,
                inp.subject.id,
                self.action,
                "leaf-01",
                "unapproved change",
                automated=self.action == "restore_baseline",
            )

        @activity.defn(name="execute_action")
        async def execute(inp: ExecuteInput) -> str:
            self.executed.append(f"{inp.proposal.action}:{inp.proposal.target}:{inp.approver}")
            return "restore_dry_run"

        return [gather, record, run_specialist, propose_fix, execute]


def inputs(env: WorkflowEnvironment, kind: str, sid: str) -> AgentInput:
    if env.supports_time_skipping:
        return AgentInput(kind, sid)
    return AgentInput(kind, sid, settle_s=1, approval_timeout_s=3, verify_after_s=1)


async def investigate(
    env: WorkflowEnvironment, world: World, decision: Decision | None, kind: str = "finding"
) -> tuple[str, str, str]:
    queue = f"q-{uuid.uuid4()}"
    sid = f"sec-{uuid.uuid4().hex[:12]}"
    async with Worker(
        env.client,
        task_queue=queue,
        workflows=[AgentInvestigationWorkflow],
        activities=world.activities(),
    ):
        handle = await start_agent_workflow(env.client, queue, inputs(env, kind, sid))
        assert handle.id == agent_run_id(kind, sid)
        again = await start_agent_workflow(env.client, queue, inputs(env, kind, sid))
        assert again.result_run_id == handle.result_run_id  # joined, not a second run
        if decision is not None:
            await handle.signal(AgentInvestigationWorkflow.decide, decision)
            await handle.signal(AgentInvestigationWorkflow.decide, Decision(False, "late"))
        result: str = await handle.result()
        status: str = await handle.query(AgentInvestigationWorkflow.status)
        head: str = await handle.query(AgentInvestigationWorkflow.audit_head)
    return result, status, head


async def test_approved_restore_runs_once_and_is_verified(env: WorkflowEnvironment) -> None:
    world = World()
    result, status, head = await investigate(env, world, Decision(True, "trupti", "ok"))
    assert result == status == "fixed"
    assert sorted(world.specialists) == [
        "config_security_checker",
        "root_cause_investigator",
        "telemetry_analyst",
    ]
    assert world.executed == ["restore_baseline:leaf-01:trupti"]
    assert world.audit == ["started", "specialists_done", "proposed", "approved", "verified"]
    assert head == f"hash-{len(world.audit)}"


async def test_rejection_changes_nothing(env: WorkflowEnvironment) -> None:
    world = World()
    result, _, _ = await investigate(env, world, Decision(False, "trupti", "not now"))
    assert result == "rejected"
    assert world.executed == []


async def test_no_decision_escalates_and_changes_nothing(env: WorkflowEnvironment) -> None:
    world = World()
    result, _, _ = await investigate(env, world, None)
    assert result == "escalated"
    assert world.executed == []
    assert world.audit[-1] == "escalated"


async def test_investigate_is_handed_to_a_person(env: WorkflowEnvironment) -> None:
    world = World(action="investigate")
    result, _, _ = await investigate(env, world, Decision(True, "trupti"))
    assert result == "handed_to_person"
    assert world.executed == []


async def test_a_subject_that_closed_meanwhile_runs_no_agents(env: WorkflowEnvironment) -> None:
    world = World(states=["resolved"])
    result, _, _ = await investigate(env, world, None, kind="incident")
    assert result == "resolved"
    assert world.specialists == []
    assert world.audit == ["closed_without_action"]
