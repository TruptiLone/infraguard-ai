"""Event-level evaluation (ADR-011).

Counting single rows rewards a detector that fires 30 times on one outage. Operators care
about *events*: was each outage noticed, how late, and how many alarms were noise. So:

1. Alerting rows on the same interface less than :data:`MERGE_GAP` apart are merged into one
   **alert episode**; its time is its first alerting row.
2. An episode **matches** a labelled event when it is on one of the event's two link ports and
   starts inside the event's tolerance window.
3. **Recall** = labelled events with at least one matching episode / labelled events.
   **Precision** = matching episodes / all episodes.
   **Detection delay** = first matching episode - labelled start (negative = before the
   minute-rounded label).
   **False episodes per device-day** = unmatched episodes / (devices x days evaluated).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd

from infraguard.ml.labels import DEFAULT_TOLERANCE, LabelledEvent

MERGE_GAP = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class Episode:
    device_id: str
    component_id: str
    start: datetime
    end: datetime


@dataclass(slots=True)
class Report:
    detector: str
    episodes: int
    matched_episodes: int
    false_episodes: int
    events: int
    detected: dict[str, float] = field(default_factory=dict)  # event_id -> delay in seconds
    device_days: float = 0.0

    @property
    def recall(self) -> float:
        return len(self.detected) / self.events if self.events else 0.0

    @property
    def precision(self) -> float:
        return self.matched_episodes / self.episodes if self.episodes else 0.0

    @property
    def false_per_device_day(self) -> float:
        return self.false_episodes / self.device_days if self.device_days else 0.0


def episodes(frame: pd.DataFrame, alerts: pd.Series[bool]) -> list[Episode]:
    hits = frame.loc[alerts.fillna(False).astype(bool), ["device_id", "component_id", "bucket"]]
    out: list[Episode] = []
    for (device, component), group in hits.groupby(["device_id", "component_id"], sort=True):
        times = group["bucket"].sort_values()
        start = prev = times.iloc[0]
        for t in times.iloc[1:]:
            if t - prev >= MERGE_GAP:
                out.append(Episode(str(device), str(component), start, prev))
                start = t
            prev = t
        out.append(Episode(str(device), str(component), start, prev))
    return out


def evaluate(
    detector: str,
    frame: pd.DataFrame,
    alerts: pd.Series[bool],
    labels: list[LabelledEvent],
    tolerance: timedelta = DEFAULT_TOLERANCE,
) -> Report:
    eps = episodes(frame, alerts)
    matched: set[int] = set()
    detected: dict[str, float] = {}
    for event in labels:
        lo, hi = event.window(tolerance)
        delays = [
            (i, (ep.start - event.start).total_seconds())
            for i, ep in enumerate(eps)
            if (ep.device_id, ep.component_id) in event.ports and lo <= ep.start <= hi
        ]
        matched.update(i for i, _ in delays)
        if delays:
            detected[event.event_id] = min(d for _, d in delays)

    span = frame["bucket"].max() - frame["bucket"].min() + timedelta(seconds=10)
    devices = frame["device_id"].nunique()
    return Report(
        detector=detector,
        episodes=len(eps),
        matched_episodes=len(matched),
        false_episodes=len(eps) - len(matched),
        events=len(labels),
        detected=detected,
        device_days=devices * span / timedelta(days=1),
    )
