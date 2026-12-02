"""Labelled events and the tolerance window used to match alerts to them (ADR-011)."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

# The dataset's labels are written to the minute, in local time, for both start and end.
# A real change can therefore sit up to a minute either side of the written time; 90 s gives
# that minute plus one 30 s sampling margin. Fixed before any detector was scored.
DEFAULT_TOLERANCE = timedelta(seconds=90)

Port = tuple[str, str]  # (device_id, component_id)


@dataclass(frozen=True, slots=True)
class LabelledEvent:
    event_id: str
    kind: str
    start: datetime
    end: datetime
    ports: frozenset[Port]  # both ends of the affected link

    def window(self, tolerance: timedelta = DEFAULT_TOLERANCE) -> tuple[datetime, datetime]:
        return self.start - tolerance, self.end + tolerance


def _ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def load_labels(path: Path) -> list[LabelledEvent]:
    with path.open(newline="") as f:
        return [
            LabelledEvent(
                event_id=row["event_id"],
                kind=row["kind"],
                start=_ts(row["start_utc"]),
                end=_ts(row["end_utc"]),
                ports=frozenset(
                    {
                        (row["device_id"], row["component_id"]),
                        (row["remote_device_id"], row["remote_component_id"]),
                    }
                ),
            )
            for row in csv.DictReader(f)
        ]
