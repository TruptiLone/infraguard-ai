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
