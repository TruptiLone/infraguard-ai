"""Alerts in, incidents out: the data model of incident correlation (ADR-014)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class Alert:
    """One symptom on one device (and maybe one port) at one time."""

    device_id: str
    time: datetime
    kind: str  # e.g. "port_down", "device_silent", "crc_errors", "fault_detected"
    component_id: str | None = None
    detail: str = ""

    @property
    def alert_id(self) -> str:
        """Deterministic: the same symptom always gets the same ID, so replays deduplicate."""
        key = f"{self.device_id}|{self.component_id or ''}|{self.kind}|{self.time.isoformat()}"
        return hashlib.sha256(key.encode()).hexdigest()[:20]


class IncidentState(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    MERGED = "merged"  # absorbed into an older incident when an alert connected the two


@dataclass(slots=True)
class Incident:
    incident_id: str
    first_seen: datetime
    last_seen: datetime
    alerts: list[Alert] = field(default_factory=list)
    state: IncidentState = IncidentState.OPEN
    root_device: str | None = None
    merged_into: str | None = None
    resolved_at: datetime | None = None

    @property
    def devices(self) -> set[str]:
        return {a.device_id for a in self.alerts}

    @staticmethod
    def id_for(first: Alert) -> str:
        """Derived from the incident's first alert, so a replay rebuilds the same IDs."""
        return "inc-" + hashlib.sha256(first.alert_id.encode()).hexdigest()[:12]
