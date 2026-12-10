"""``python -m infraguard.workflows worker | approve ID | reject ID | investigate KIND ID |
schedule-retrain``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from temporalio.client import Client
from temporalio.worker import Worker

from infraguard.common.db import connect
from infraguard.common.logging import configure_logging
from infraguard.common.settings import Settings, get_settings
from infraguard.workflows.activities import IncidentActivities, retrain_model
from infraguard.workflows.agentic import AgentInvestigationWorkflow
from infraguard.workflows.client import (
    agent_run_id,
    ensure_retrain_schedule,
    send_decision,
    start_agent_workflow,
)
from infraguard.workflows.contracts import AgentInput, Decision
from infraguard.workflows.incident import IncidentResponseWorkflow
from infraguard.workflows.retrain import RetrainWorkflow

log = logging.getLogger(__name__)


def agent_activities(settings: Settings) -> list[Callable[..., Any]]:
    """The agent activities, or none if the ``agents`` extra is not installed."""
    try:
        from infraguard.agents.loop import Budget
        from infraguard.agents.model import ClaudeModel, ModelClient
        from infraguard.agents.reader import InfraGuardReader
        from infraguard.workflows.agent_activities import AgentActivities
    except ImportError:
        log.warning("agents extra not installed: agent investigations cannot run here")
        return []

    def model() -> ModelClient | None:
        # No key: the workflow still runs and falls back to the M7 rules (ADR-021).
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return None
        return ClaudeModel.from_env(settings.agent_model, settings.agent_effort)

    acts = AgentActivities(
        lambda: connect(settings),
        lambda: InfraGuardReader.connect(
            settings.agent_api_url, settings.agent_api_key.get_secret_value()
        ),
        model,
        Budget(
            settings.agent_max_turns, settings.agent_max_tool_calls, settings.agent_token_budget
        ),
    )
    return [
        acts.gather_subject,
        acts.record,
        acts.run_specialist,
        acts.propose_fix,
        acts.execute_action,
    ]


async def run_worker(client: Client, task_queue: str) -> None:
    settings = get_settings()
    acts = IncidentActivities(lambda: connect(settings))
    with ThreadPoolExecutor(max_workers=8) as pool:
        worker = Worker(
            client,
            task_queue=task_queue,
            workflows=[IncidentResponseWorkflow, RetrainWorkflow, AgentInvestigationWorkflow],
            activities=[
                acts.gather_evidence,
                acts.propose_remediation,
                acts.apply_remediation,
                acts.record_action,
                retrain_model,
                *agent_activities(settings),
            ],
            activity_executor=pool,
        )
        log.info("worker polling %s", task_queue)
        await worker.run()


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.temporal_address:
        raise SystemExit("set INFRAGUARD_TEMPORAL_ADDRESS (for example localhost:7233)")
    client = await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace)
    queue = settings.temporal_task_queue
    if args.cmd == "worker":
        await run_worker(client, queue)
    elif args.cmd in ("approve", "reject"):
        await send_decision(
            client, args.workflow_id, Decision(args.cmd == "approve", args.by, args.note)
        )
        verb = "approved" if args.cmd == "approve" else "rejected"
        print(f"{verb} {args.workflow_id} as {args.by}")
    elif args.cmd == "investigate":
        await start_agent_workflow(
            client, queue, AgentInput(args.kind, args.subject_id, settle_s=0)
        )
        print(f"investigation {agent_run_id(args.kind, args.subject_id)} started")
    elif args.cmd == "schedule-retrain":
        created = await ensure_retrain_schedule(client, queue, args.cron)
        print("schedule created" if created else "schedule already exists")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.workflows")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("worker", help="run the Temporal worker")
    for name in ("approve", "reject"):
        p = sub.add_parser(name, help=f"{name} a proposed fix (incident or agent run)")
        p.add_argument("workflow_id", help="incident ID, or agent-<kind>-<id> for agent runs")
        p.add_argument("--by", required=True, help="who decides (recorded in the audit log)")
        p.add_argument("--note", default="")
    p = sub.add_parser("investigate", help="start an agent investigation by hand")
    p.add_argument("kind", choices=["incident", "finding"])
    p.add_argument("subject_id")
    p = sub.add_parser("schedule-retrain", help="create the nightly retrain schedule")
    p.add_argument("--cron", default="0 2 * * *")
    args = ap.parse_args()
    configure_logging(get_settings().log_level)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
