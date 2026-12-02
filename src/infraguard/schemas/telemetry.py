"""Telemetry event schema, version 1.

Design rules (see ADR-003 and ADR-004):

* Every event carries ``schema_version``. Inside a version, changes are additive only.
* ``event_id`` is *deterministic*: the same measurement always gets the same ID, no matter
  how many times it is produced, replayed or re-consumed. The database enforces uniqueness on
  it, which is what makes replays safe (idempotency), rather than any exactly-once claim.
* The ID is derived from *identity* fields only (who measured what, when, from which source),
  never from ``value``. Two events with the same identity but different values are a
  conflict to surface, not two separate facts.
* Missing data is ``value=None`` plus the ``MISSING`` quality flag, never ``0``.
"""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

SCHEMA_VERSION: Literal[1] = 1

Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:/-]+$"
    ),
]


class MetricType(StrEnum):
    """How a metric's value behaves over time."""

    GAUGE = "gauge"  # can go up and down: temperature, CPU %, optical power
    COUNTER = "counter"  # cumulative, only increases until a reset or wrap: CRC errors, octets


class QualityFlag(StrEnum):
    """Data-quality annotations carried with the event, never silently dropped."""

    MISSING = "missing"  # the source reported no value
    OUT_OF_RANGE = "out_of_range"  # value outside the physical range for the metric
    CLOCK_SKEW = "clock_skew"  # event_time far from ingest time
    COUNTER_RESET = "counter_reset"  # counter went backwards (reboot or wrap)
    DUPLICATE = "duplicate"  # same identity seen before with a different value


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware (e.g. ending in Z or +00:00)")
    return value.astimezone(UTC)


def compute_event_id(
    *,
    source: str,
    device_id: str,
    component_id: str | None,
    metric_name: str,
    event_time: datetime,
) -> str:
    """Return a stable 32-hex-character ID for one measurement.

    The timestamp is normalised to UTC with microsecond precision first, so
    ``10:00:00+02:00`` and ``08:00:00Z`` produce the same ID.
    """
    ts = _to_utc(event_time).isoformat(timespec="microseconds")
    key = "|".join((f"v{SCHEMA_VERSION}", source, device_id, component_id or "-", metric_name, ts))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


class TelemetryEvent(BaseModel):
    """One metric sample from one device (or one component of a device)."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_enum_values=False)

    schema_version: Literal[1] = SCHEMA_VERSION
    event_id: str = Field(default="", description="Deterministic; computed if omitted.")
    source: Identifier = Field(description="Producer of the event, e.g. simulator, cisco-replay.")
    device_id: Identifier
    site_id: Identifier
    component_id: Identifier | None = Field(default=None, description="Port, line card, optic.")
    event_time: datetime = Field(description="When the device measured the value (UTC).")
    ingest_time: datetime | None = Field(default=None, description="Set by the ingest service.")
    boot_id: str | None = Field(default=None, max_length=64, description="Detects reboots.")
    metric_name: Identifier
    metric_type: MetricType
    value: float | None
    unit: Annotated[str, StringConstraints(min_length=1, max_length=32)]
    quality_flags: frozenset[QualityFlag] = frozenset()

    @field_validator("event_time", "ingest_time")
    @classmethod
    def _require_utc(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _to_utc(value)

    @field_validator("value")
    @classmethod
    def _finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("value must be a finite number or null")
        return value

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.value is None and QualityFlag.MISSING not in self.quality_flags:
            raise ValueError("a null value must carry the 'missing' quality flag")
        if self.metric_type is MetricType.COUNTER and self.value is not None and self.value < 0:
            raise ValueError("counter values cannot be negative")
        expected = compute_event_id(
            source=self.source,
            device_id=self.device_id,
            component_id=self.component_id,
            metric_name=self.metric_name,
            event_time=self.event_time,
        )
        if not self.event_id:
            object.__setattr__(self, "event_id", expected)
        elif self.event_id != expected:
            raise ValueError("event_id does not match the event's identity fields")
        return self

    def to_kafka_key(self) -> bytes:
        """Partition key: per-device ordering is what downstream rate maths needs."""
        return self.device_id.encode("utf-8")

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json().encode("utf-8")
