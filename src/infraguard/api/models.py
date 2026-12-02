"""Response models: the API's public contract, separate from DB rows and Kafka events."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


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
