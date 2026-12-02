"""Versioned event contracts shared by every service."""

from infraguard.schemas.telemetry import (
    SCHEMA_VERSION,
    MetricType,
    QualityFlag,
    TelemetryEvent,
    compute_event_id,
)

__all__ = ["SCHEMA_VERSION", "MetricType", "QualityFlag", "TelemetryEvent", "compute_event_id"]
