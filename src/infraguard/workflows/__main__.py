"""``python -m infraguard.workflows worker | approve ID | reject ID | schedule-retrain``."""

from __future__ import annotations

import argparse
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from infraguard.common.db import connect
from infraguard.common.logging import configure_logging
from infraguard.common.settings import get_settings
from infraguard.workflows.activities import IncidentActivities, retrain_model
from infraguard.workflows.client import ensure_retrain_schedule, send_decision
from infraguard.workflows.contracts import Decision
from infraguard.workflows.incident import IncidentResponseWorkflow
from infraguard.workflows.retrain import RetrainWorkflow

log = logging.getLogger(__name__)


async def run_worker(client: Client, task_queue: str) -> None:
    settings = get_settings()
    acts = IncidentActivities(lambda: connect(settings))
    with ThreadPoolExecutor(max_workers=8) as pool:
        worker = Worker(
            client,
            task_queue=task_queue,
            workflows=[IncidentResponseWorkflow, RetrainWorkflow],
            activities=[
                acts.gather_evidence,
                acts.propose_remediation,
                acts.apply_remediation,
                acts.record_action,
                retrain_model,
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
            client, args.incident_id, Decision(args.cmd == "approve", args.by, args.note)
        )
        verb = "approved" if args.cmd == "approve" else "rejected"
        print(f"{verb} {args.incident_id} as {args.by}")
    elif args.cmd == "schedule-retrain":
        created = await ensure_retrain_schedule(client, queue, args.cron)
        print("schedule created" if created else "schedule already exists")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.workflows")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("worker", help="run the Temporal worker")
    for name in ("approve", "reject"):
        p = sub.add_parser(name, help=f"{name} the proposed fix for an incident")
        p.add_argument("incident_id")
        p.add_argument("--by", required=True, help="who decides (recorded in the audit log)")
        p.add_argument("--note", default="")
    p = sub.add_parser("schedule-retrain", help="create the nightly retrain schedule")
    p.add_argument("--cron", default="0 2 * * *")
    args = ap.parse_args()
    configure_logging(get_settings().log_level)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
