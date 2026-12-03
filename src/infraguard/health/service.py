"""Periodic health evaluation: DB signals -> rules -> state machine -> DB and metrics."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import psycopg
from prometheus_client import Counter as PromCounter
from prometheus_client import Gauge, Histogram

from infraguard.common.heartbeat import beat
from infraguard.health import repository as repo
from infraguard.health.state import HealthConfig, HealthState, advance, assess

log = logging.getLogger(__name__)

DEVICES = Gauge("infraguard_devices", "Devices by current health state", ["state"])
DATA_AGE_MAX = Gauge(
    "infraguard_health_data_age_max_seconds",
    "Age of the newest sample from the device that has been quiet the longest",
)
TRANSITIONS = PromCounter(
    "infraguard_health_transitions_total", "Health state changes", ["to_state"]
)
EVAL_SECONDS = Histogram(
    "infraguard_health_evaluation_seconds",
    "Time to evaluate the whole fleet once",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
LAST_EVAL = Gauge(
    "infraguard_health_last_evaluation_timestamp_seconds", "Wall time of the last evaluation"
)

ClockMode = Literal["wall", "data"]


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    now: datetime | None
    states: dict[HealthState, int]
    transitions: int


class HealthService:
    def __init__(
        self,
        conn: psycopg.Connection[Any],
        cfg: HealthConfig,
        *,
        clock_mode: ClockMode = "wall",
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.conn = conn
        self.cfg = cfg
        self.clock_mode = clock_mode
        self.wall_clock = wall_clock
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _now(self) -> datetime | None:
        if self.clock_mode == "data":
            # Replays carry old timestamps; judge freshness against the newest data instead.
            return repo.data_clock(self.conn)
        return self.wall_clock()

    def evaluate_once(self) -> EvaluationResult:
        started = time.perf_counter()
        now = self._now()
        if now is None:  # no device has ever reported
            return EvaluationResult(None, {}, 0)
        signals = repo.load_signals(self.conn, now, self.cfg)
        previous = repo.load_health(self.conn)
        updates = []
        for s in signals:
            prev = previous.get(s.device_id)
            new = advance(prev, assess(s, now, self.cfg), s.device_id, now, self.cfg)
            updates.append((prev, new))
            if prev is None or prev.state is not new.state:
                TRANSITIONS.labels(new.state.value).inc()
                log.info(
                    "health transition",
                    extra={
                        "fields": {
                            "device_id": s.device_id,
                            "from": prev.state.value if prev else None,
                            "to": new.state.value,
                            "reasons": list(new.reasons),
                        }
                    },
                )
        transitions = repo.save(self.conn, updates)

        states = Counter(new.state for _, new in updates)
        for st in HealthState:
            DEVICES.labels(st.value).set(states.get(st, 0))
        ages = [(now - s.last_seen).total_seconds() for s in signals if s.last_seen]
        DATA_AGE_MAX.set(max(ages, default=0.0))
        EVAL_SECONDS.observe(time.perf_counter() - started)
        LAST_EVAL.set_to_current_time()
        return EvaluationResult(now, dict(states), transitions)

    def run(self, interval_s: float) -> None:
        while not self._stop.is_set():
            try:
                self.evaluate_once()
            except psycopg.OperationalError:
                log.exception("health evaluation failed; retrying next interval")
            beat()
            self._stop.wait(interval_s)
