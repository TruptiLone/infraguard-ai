"""Starting and steering workflows from outside: the correlator, the CLI, the scheduler."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleSpec,
    WorkflowHandle,
)
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from infraguard.correlation.model import Incident
from infraguard.workflows.contracts import Decision, IncidentInput
from infraguard.workflows.incident import IncidentResponseWorkflow
from infraguard.workflows.retrain import SCHEDULE_ID, RetrainWorkflow

log = logging.getLogger(__name__)


async def start_incident_workflow(
    client: Client, task_queue: str, inp: IncidentInput
) -> WorkflowHandle[Any, str] | None:
    """Start the response workflow for an incident. Returns None if it already exists.

    The workflow ID *is* the incident ID, and duplicates are rejected, so the correlator can
    call this as often as it likes: one incident never gets two workflows.
    """
    try:
        return await client.start_workflow(
            IncidentResponseWorkflow.run,
            inp,
            id=inp.incident_id,
            task_queue=task_queue,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
    except WorkflowAlreadyStartedError:
        return None


async def send_decision(client: Client, incident_id: str, decision: Decision) -> None:
    await client.get_workflow_handle(incident_id).signal(IncidentResponseWorkflow.decide, decision)


async def ensure_retrain_schedule(client: Client, task_queue: str, cron: str = "0 2 * * *") -> bool:
    """Create the nightly retrain schedule. Returns False if it already exists."""
    try:
        await client.create_schedule(
            SCHEDULE_ID,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    RetrainWorkflow.run,
                    "docs/results/m5-detection-cisco.md",
                    id="infraguard-retrain",
                    task_queue=task_queue,
                    execution_timeout=timedelta(hours=2),
                ),
                spec=ScheduleSpec(cron_expressions=[cron]),
            ),
        )
    except ScheduleAlreadyRunningError:
        return False
    return True


class IncidentWorkflowStarter:
    """A plain callable for the (synchronous) correlation service."""

    def __init__(self, address: str, namespace: str, task_queue: str) -> None:
        self.address = address
        self.namespace = namespace
        self.task_queue = task_queue

    def __call__(self, incident: Incident) -> None:
        async def go() -> bool:
            client = await Client.connect(self.address, namespace=self.namespace)
            handle = await start_incident_workflow(
                client, self.task_queue, IncidentInput(incident.incident_id)
            )
            return handle is not None

        if asyncio.run(go()):
            log.info("started incident workflow %s", incident.incident_id)
