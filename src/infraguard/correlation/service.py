"""Correlation service: health transitions -> alerts -> incidents, every few seconds.

Each cycle re-correlates every alert of the last ``horizon`` from scratch. Because the
correlator is deterministic and incident IDs come from each incident's first alert, a
re-run rebuilds the same incidents, and the upserts change only what is new. There is no
in-memory state to lose on a restart. Incidents that start too close to the horizon's edge
are left alone, since their first alert may be outside what this cycle loaded.

New incidents can start an incident-response workflow in Temporal (ADR-015). The workflow ID
is the incident ID, so a second start for the same incident is refused by Temporal itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import psycopg
from prometheus_client import Gauge, Histogram

from infraguard.common.heartbeat import beat
from infraguard.correlation import repository as repo
from infraguard.correlation.correlator import CorrelationConfig, Correlator
from infraguard.correlation.model import Incident, IncidentState
from infraguard.health import repository as health_repo
from infraguard.topology.graph import FabricGraph

log = logging.getLogger(__name__)

INCIDENTS = Gauge("infraguard_incidents", "Incidents in the horizon by state", ["state"])
CYCLE_SECONDS = Histogram(
    "infraguard_correlation_cycle_seconds",
    "Time to load, correlate and save one cycle",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)

OnNewIncident = Callable[[Incident], None]


@dataclass(frozen=True, slots=True)
class CycleResult:
    now: datetime | None
    alerts: int
    incidents: int
    changed: int
    new_open: list[str]


class CorrelationService:
    def __init__(
        self,
        conn: psycopg.Connection[Any],
        graph: FabricGraph,
        cfg: CorrelationConfig,
        *,
        horizon: timedelta = timedelta(hours=24),
        clock_mode: Literal["wall", "data"] = "wall",
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        on_new_incident: OnNewIncident | None = None,
    ) -> None:
        self.conn = conn
        self.graph = graph
        self.cfg = cfg
        self.horizon = horizon
        self.clock_mode = clock_mode
        self.wall_clock = wall_clock
        self.on_new_incident = on_new_incident
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _now(self) -> datetime | None:
        if self.clock_mode == "data":
            return health_repo.data_clock(self.conn)
        return self.wall_clock()

    def run_once(self) -> CycleResult:
        started = time.perf_counter()
        now = self._now()
        if now is None:
            return CycleResult(None, 0, 0, 0, [])
        since = now - self.horizon
        alerts = repo.load_alerts(self.conn, since, now)
        correlator = Correlator(self.graph, self.cfg)
        correlator.run(alerts)
        correlator.tick(now)
        edge = since + self.cfg.window + self.cfg.resolve_after
        incidents = [i for i in correlator.incidents.values() if i.first_seen >= edge]
        before = repo.known_ids(self.conn)
        changed = repo.save(self.conn, incidents)

        new_open = [
            i for i in incidents if i.incident_id not in before and i.state is IncidentState.OPEN
        ]
        if self.on_new_incident is not None:
            for inc in new_open:
                try:
                    self.on_new_incident(inc)
                except Exception:  # a workflow engine outage must not stop correlation
                    log.exception("could not start a workflow for %s", inc.incident_id)

        counts = Counter(str(i.state) for i in incidents)
        for state in IncidentState:
            INCIDENTS.labels(state=str(state)).set(counts.get(str(state), 0))
        CYCLE_SECONDS.observe(time.perf_counter() - started)
        return CycleResult(
            now, len(alerts), len(incidents), changed, [i.incident_id for i in new_open]
        )

    def run(self, interval_s: float) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except psycopg.Error:
                log.exception("correlation cycle failed; retrying next interval")
            beat()
            self._stop.wait(interval_s)
