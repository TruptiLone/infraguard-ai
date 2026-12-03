"""The incident-response and retrain workflows on a real Temporal test server (M7).

By default this uses Temporal's time-skipping test server, so a four-hour approval timeout
takes milliseconds. Set ``INFRAGUARD_TEMPORAL_CLI`` to a ``temporal`` binary to run against
a local dev server instead (no time skipping, so the timeouts are shortened). Activities are
fakes with the real names: the workflow logic is what is under test here; the database
activities are covered by ``test_correlation_service.py``.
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

from infraguard.workflows.activities import propose
from infraguard.workflows.client import start_incident_workflow
from infraguard.workflows.contracts import (
    AuditEntry,
    Decision,
    Evidence,
    IncidentInput,
    Proposal,
    RetrainResult,
)
from infraguard.workflows.incident import IncidentResponseWorkflow
from infraguard.workflows.retrain import RetrainWorkflow

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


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
class FakeWorld:
    """What the activities would read from and write to the database."""

    states: list[str] = field(default_factory=lambda: ["open", "open"])
    health_after: dict[str, str] = field(default_factory=lambda: {"leaf-01": "healthy"})
    audit: list[str] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)
    reads: int = 0

    def activities(self) -> list[object]:
        @activity.defn(name="gather_evidence")
        async def gather_evidence(incident_id: str) -> Evidence:
            state = self.states[min(self.reads, len(self.states) - 1)]
            health = self.health_after if self.reads else {"leaf-01": "fault_detected"}
            self.reads += 1
            return Evidence(
                incident_id, state, "leaf-01", ["leaf-01", "spine-01"], {"port_down": 2}, health
            )

        @activity.defn(name="propose_remediation")
        async def propose_remediation(evidence: Evidence) -> Proposal:
            return propose(evidence)

        @activity.defn(name="apply_remediation")
        async def apply_remediation(proposal: Proposal) -> None:
            self.applied.append(f"{proposal.action}:{proposal.target}")

        @activity.defn(name="record_action")
        async def record_action(entry: AuditEntry) -> None:
            self.audit.append(entry.action)

        @activity.defn(name="retrain_model")
        async def retrain_model(report_path: str) -> RetrainResult:
            return RetrainResult(ok=True, report_path=report_path)

        return [
            gather_evidence,
            propose_remediation,
            apply_remediation,
            record_action,
            retrain_model,
        ]


def short(env: WorkflowEnvironment, iid: str) -> IncidentInput:
    if env.supports_time_skipping:
        return IncidentInput(iid)  # the real defaults: 2 min, 4 h, 5 min
    return IncidentInput(iid, settle_s=1, approval_timeout_s=3, verify_after_s=1)


async def run_incident(
    env: WorkflowEnvironment, world: FakeWorld, decision: Decision | None
) -> tuple[str, str]:
    queue = f"q-{uuid.uuid4()}"
    iid = f"inc-{uuid.uuid4().hex[:12]}"
    async with Worker(
        env.client,
        task_queue=queue,
        workflows=[IncidentResponseWorkflow],
        activities=world.activities(),
    ):
        # Use the handle from the start call: on the time-skipping server only that handle
        # lets time skip while waiting for the result.
        handle = await start_incident_workflow(env.client, queue, short(env, iid))
        assert handle is not None
        if decision is not None:
            # Decisions may arrive before the proposal; the first one is kept either way.
            await handle.signal(IncidentResponseWorkflow.decide, decision)
            await handle.signal(IncidentResponseWorkflow.decide, Decision(False, "late"))
        result: str = await handle.result()
        status: str = await handle.query(IncidentResponseWorkflow.status)
    return result, status


@pytest.mark.asyncio(loop_scope="module")
async def test_approved_fix_is_applied_and_verified(env: WorkflowEnvironment) -> None:
    world = FakeWorld()
    result, status = await run_incident(env, world, Decision(True, "trupti", "go"))
    assert result == status == "fixed"
    assert world.applied == ["check_link:leaf-01"]
    assert world.audit == ["proposed", "approved", "verified"]


@pytest.mark.asyncio(loop_scope="module")
async def test_fix_that_does_not_help_is_reported(env: WorkflowEnvironment) -> None:
    world = FakeWorld(health_after={"leaf-01": "fault_detected"})
    result, _ = await run_incident(env, world, Decision(True, "trupti"))
    assert result == "not_fixed"


@pytest.mark.asyncio(loop_scope="module")
async def test_rejection_changes_nothing(env: WorkflowEnvironment) -> None:
    world = FakeWorld()
    result, _ = await run_incident(env, world, Decision(False, "trupti", "maintenance window"))
    assert result == "rejected"
    assert world.applied == []
    assert world.audit == ["proposed", "rejected"]


@pytest.mark.asyncio(loop_scope="module")
async def test_no_decision_escalates_instead_of_acting(env: WorkflowEnvironment) -> None:
    world = FakeWorld()
    result, status = await run_incident(env, world, None)
    assert result == status == "escalated"
    assert world.applied == []
    assert world.audit == ["proposed", "escalated"]


@pytest.mark.asyncio(loop_scope="module")
async def test_incident_merged_while_settling_closes_without_action(
    env: WorkflowEnvironment,
) -> None:
    world = FakeWorld(states=["merged"])
    result, _ = await run_incident(env, world, Decision(True, "trupti"))
    assert result == "merged"
    assert world.audit == ["closed_without_action"]
    assert world.applied == []


@pytest.mark.asyncio(loop_scope="module")
async def test_one_workflow_per_incident(env: WorkflowEnvironment) -> None:
    queue = f"q-{uuid.uuid4()}"
    iid = f"inc-{uuid.uuid4().hex[:12]}"
    world = FakeWorld()
    async with Worker(
        env.client,
        task_queue=queue,
        workflows=[IncidentResponseWorkflow],
        activities=world.activities(),
    ):
        handle = await start_incident_workflow(env.client, queue, short(env, iid))
        assert handle is not None
        assert await start_incident_workflow(env.client, queue, short(env, iid)) is None
        await handle.signal(IncidentResponseWorkflow.decide, Decision(False, "trupti"))
        assert await handle.result() == "rejected"
    # Finished workflows keep their ID too: the incident is never handled twice.
    assert await start_incident_workflow(env.client, queue, short(env, iid)) is None


@pytest.mark.asyncio(loop_scope="module")
async def test_retrain_workflow_runs_the_activity(env: WorkflowEnvironment) -> None:
    queue = f"q-{uuid.uuid4()}"
    async with Worker(
        env.client,
        task_queue=queue,
        workflows=[RetrainWorkflow],
        activities=FakeWorld().activities(),
    ):
        result = await env.client.execute_workflow(
            RetrainWorkflow.run, "report.md", id=f"retrain-{uuid.uuid4()}", task_queue=queue
        )
    assert result == RetrainResult(ok=True, report_path="report.md")
