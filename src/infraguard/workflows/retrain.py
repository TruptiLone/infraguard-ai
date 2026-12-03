"""RetrainWorkflow and its schedule: retrain the M5 detectors on a timer, durably.

A cron job would also run the trainer nightly, but would not retry a failed run, keep a
history of runs, or let us pause, backfill or trigger it by hand. A Temporal Schedule does.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from infraguard.workflows.contracts import RetrainResult

SCHEDULE_ID = "infraguard-retrain-nightly"


@workflow.defn
class RetrainWorkflow:
    @workflow.run
    async def run(self, report_path: str) -> RetrainResult:
        result: RetrainResult = await workflow.execute_activity(
            "retrain_model",
            report_path,
            result_type=RetrainResult,
            start_to_close_timeout=timedelta(hours=1),
            retry_policy=RetryPolicy(maximum_attempts=2),
        )
        return result
