"""Response models: the API's public contract, separate from DB rows and Kafka events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class Device(BaseModel):
    device_id: str
    site_id: str
    first_seen: datetime
    last_seen: datetime
    last_boot_id: str | None
    stale: bool  # True when no telemetry within the freshness window: unknown, not healthy
    health: str | None = None  # state from the health service; None until first evaluated


class DeviceList(BaseModel):
    items: list[Device]
    next_cursor: str | None


class MetricPoint(BaseModel):
    event_time: datetime
    component_id: str | None
    metric_name: str
    value: float | None
    unit: str
    quality_flags: list[str]


class MetricSeries(BaseModel):
    device_id: str
    start: datetime
    end: datetime
    points: list[MetricPoint]
    truncated: bool


class HealthTransition(BaseModel):
    at: datetime
    from_state: str | None
    to_state: str
    reasons: list[str]


class DeviceHealth(BaseModel):
    device_id: str
    state: str
    since: datetime
    reasons: list[str]
    evaluated_at: datetime
    transitions: list[HealthTransition]  # newest first


class FleetHealthItem(BaseModel):
    device_id: str
    state: str
    since: datetime
    reasons: list[str]


class FleetHealth(BaseModel):
    counts: dict[str, int]
    attention: list[FleetHealthItem]  # every device that is not healthy, worst first


class IncidentSummary(BaseModel):
    incident_id: str
    state: str  # open | resolved | merged
    root_device: str | None
    first_seen: datetime
    last_seen: datetime
    resolved_at: datetime | None
    merged_into: str | None
    devices: list[str]
    alert_count: int


class IncidentList(BaseModel):
    items: list[IncidentSummary]  # newest activity first


class IncidentAlert(BaseModel):
    alert_id: str
    device_id: str
    component_id: str | None
    kind: str
    at: datetime
    detail: str


class IncidentAction(BaseModel):
    at: datetime
    actor: str
    action: str
    detail: dict[str, Any]


class IncidentDetail(IncidentSummary):
    alerts: list[IncidentAlert]  # oldest first
    actions: list[IncidentAction]  # the audit log, oldest first


class SecurityFinding(BaseModel):
    finding_id: str
    device_id: str
    kind: str
    rule: str
    severity: str
    state: str
    first_seen: datetime
    last_seen: datetime
    resolved_at: datetime | None
    occurrences: int
    summary: str
    detail: dict[str, Any]


class SecurityFindingList(BaseModel):
    items: list[SecurityFinding]  # most severe first, then most recent


class ConfigChange(BaseModel):
    path: str
    kind: str
    old: Any = None
    new: Any = None


class DeviceConfigStatus(BaseModel):
    device_id: str
    snapshot_hash: str | None
    snapshot_at: datetime | None
    baseline_hash: str | None
    approved_by: str | None
    approved_at: datetime | None
    matches_baseline: bool | None  # None when there is no snapshot or no baseline yet
    changes: list[ConfigChange]  # since the baseline; secret values redacted


class AgentDecisionRequest(BaseModel):
    approved: bool
    note: str = Field(default="", max_length=500)


class AgentDecision(BaseModel):
    run_id: str
    approved: bool
    approver: str  # the API key's client name: who decided is authenticated, not typed in


class AgentAuditItem(BaseModel):
    seq: int
    at: datetime
    actor: str
    action: str
    detail: dict[str, Any]
    hash: str


class AgentAudit(BaseModel):
    run_id: str
    items: list[AgentAuditItem]
    chain_intact: bool
    first_broken_seq: int | None
