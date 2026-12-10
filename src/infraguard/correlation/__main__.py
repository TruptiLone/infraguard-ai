"""Entry point: ``python -m infraguard.correlation``."""

from __future__ import annotations

import signal
from datetime import timedelta
from pathlib import Path
from types import FrameType

from prometheus_client import start_http_server

from infraguard.common.db import connect
from infraguard.common.logging import configure_logging
from infraguard.common.settings import Settings, get_settings
from infraguard.correlation.correlator import CorrelationConfig
from infraguard.correlation.service import CorrelationService, OnNewIncident
from infraguard.simulator import build_leaf_spine
from infraguard.topology.graph import FabricGraph


def load_graph(settings: Settings) -> FabricGraph:
    if settings.inventory_path:
        return FabricGraph.from_file(Path(settings.inventory_path))
    return FabricGraph.from_topology(build_leaf_spine())


def workflow_starter(settings: Settings) -> OnNewIncident | None:
    if not settings.temporal_address:
        return None
    if settings.incident_responder == "agents":
        from infraguard.workflows.client import AgentWorkflowStarter

        start = AgentWorkflowStarter(
            settings.temporal_address,
            settings.temporal_namespace,
            settings.temporal_task_queue,
            "incident",
        )
        return lambda incident: start(incident.incident_id)
    from infraguard.workflows.client import IncidentWorkflowStarter

    return IncidentWorkflowStarter(
        settings.temporal_address, settings.temporal_namespace, settings.temporal_task_queue
    )


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    start_http_server(settings.metrics_port)
    cfg = CorrelationConfig(
        window=timedelta(seconds=settings.correlation_window_s),
        resolve_after=timedelta(seconds=settings.correlation_resolve_after_s),
    )
    with connect(settings) as conn:
        service = CorrelationService(
            conn,
            load_graph(settings),
            cfg,
            horizon=timedelta(hours=settings.correlation_horizon_hours),
            clock_mode=settings.health_clock,
            on_new_incident=workflow_starter(settings),
        )

        def _shutdown(signum: int, frame: FrameType | None) -> None:
            service.stop()

        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
        service.run(settings.correlation_interval_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
