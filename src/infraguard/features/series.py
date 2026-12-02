"""Stateful, per-series feature computation.

A *series* is one (device, component, metric). For every new sample we compute:

* ``value``: the gauge value, or for counters the per-second **rate**
  ``(v_now - v_prev) / (t_now - t_prev)``;
* ``ewma`` and ``ewm_std``: exponentially weighted mean and standard deviation of ``value``;
* ``zscore``: how unusual this value is compared with the EWMA *before* this sample.

The rules that make this production-safe (each has a unit test):

* **Counter resets.** If a counter goes down, or the device's ``boot_id`` changes, the device
  rebooted or the counter wrapped. We emit no rate (never a negative rate), flag
  ``counter_reset`` and start again from the new value.
* **Gaps.** If the previous sample is older than ``max_gap``, a rate over that gap would hide
  what happened inside it. We emit no rate and flag ``gap``.
* **Late, duplicate and out-of-order samples.** Callers sort each batch by event time. A sample
  not newer than the last one processed for its series is dropped and counted, because
  re-ordering state that has already been emitted would change published features.
* **Missing values** are passed through as missing; they never update the statistics.

This module is pure Python with no Spark dependency, so the logic is tested in milliseconds
and the Spark job is a thin wrapper around it.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

FEATURE_VERSION = 1


@dataclass(frozen=True, slots=True)
class FeatureConfig:
    alpha: float = 0.2  # EWMA weight of the newest value (higher = reacts faster)
    warmup: int = 5  # samples before a z-score is trusted
    max_gap: timedelta = timedelta(seconds=60)
    min_std: float = 1e-9  # avoid dividing by ~0 on perfectly flat series


@dataclass(frozen=True, slots=True)
class SeriesState:
    last_time: datetime | None = None
    last_raw: float | None = None
    last_boot_id: str | None = None
    ewma: float | None = None
    ewm_var: float = 0.0
    n: int = 0
    dropped_late: int = 0


@dataclass(frozen=True, slots=True)
class Sample:
    event_id: str
    event_time: datetime
    value: float | None
    is_counter: bool
    boot_id: str | None = None


@dataclass(frozen=True, slots=True)
class FeatureRow:
    feature_id: str
    source_event_id: str
    event_time: datetime
    value: float | None  # gauge value or counter rate per second
    ewma: float | None
    ewm_std: float | None
    zscore: float | None
    flags: tuple[str, ...] = field(default_factory=tuple)


def feature_id(event_id: str) -> str:
    """Deterministic: replaying the same event always yields the same feature row ID."""
    return hashlib.sha256(f"f{FEATURE_VERSION}|{event_id}".encode()).hexdigest()[:32]


def step(
    state: SeriesState, sample: Sample, cfg: FeatureConfig = FeatureConfig()
) -> tuple[SeriesState, FeatureRow | None]:
    """Advance one series by one sample. Returns the new state and the row to emit (if any)."""
    if state.last_time is not None and sample.event_time <= state.last_time:
        return replace(state, dropped_late=state.dropped_late + 1), None

    flags: list[str] = []

    def emit(value: float | None, new: SeriesState) -> tuple[SeriesState, FeatureRow]:
        z = None
        std_before = math.sqrt(state.ewm_var) if state.n > 0 else None
        if value is not None and state.ewma is not None and state.n >= cfg.warmup:
            z = (value - state.ewma) / max(std_before or 0.0, cfg.min_std)
        new_std = math.sqrt(new.ewm_var) if new.n > 0 else None
        row = FeatureRow(
            feature_id=feature_id(sample.event_id),
            source_event_id=sample.event_id,
            event_time=sample.event_time,
            value=value,
            ewma=new.ewma,
            ewm_std=new_std,
            zscore=z,
            flags=tuple(flags),
        )
        return new, row

    if sample.value is None:
        flags.append("missing")
        return emit(None, replace(state, last_time=sample.event_time))

    value: float | None
    if not sample.is_counter:
        value = sample.value
    elif state.last_time is None or state.last_raw is None:
        value = None  # first sample of a counter: no rate yet
        flags.append("first_sample")
    elif sample.value < state.last_raw or (
        sample.boot_id is not None
        and state.last_boot_id is not None
        and sample.boot_id != state.last_boot_id
    ):
        value = None
        flags.append("counter_reset")
    elif sample.event_time - state.last_time > cfg.max_gap:
        value = None
        flags.append("gap")
    else:
        dt = (sample.event_time - state.last_time).total_seconds()
        value = (sample.value - state.last_raw) / dt

    base = replace(
        state, last_time=sample.event_time, last_raw=sample.value, last_boot_id=sample.boot_id
    )
    if value is None:
        return emit(None, base)

    if state.ewma is None:
        updated = replace(base, ewma=value, ewm_var=0.0, n=1)
    else:
        # West's incremental EWMA mean and variance.
        diff = value - state.ewma
        incr = cfg.alpha * diff
        ewma = state.ewma + incr
        ewm_var = (1 - cfg.alpha) * (state.ewm_var + diff * incr)
        updated = replace(base, ewma=ewma, ewm_var=ewm_var, n=state.n + 1)
    return emit(value, updated)


def run(
    state: SeriesState, samples: list[Sample], cfg: FeatureConfig = FeatureConfig()
) -> tuple[SeriesState, list[FeatureRow]]:
    """Process a batch for one series: sort by event time, then step through it."""
    rows: list[FeatureRow] = []
    for sample in sorted(samples, key=lambda s: (s.event_time, s.event_id)):
        state, row = step(state, sample, cfg)
        if row is not None:
            rows.append(row)
    return state, rows
