"""Pure parsing/validation, kept free of Kafka and SQL so it is trivially unit-testable."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from infraguard.schemas import TelemetryEvent

MAX_MESSAGE_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class Invalid:
    reason: str
    detail: str


def parse_message(raw: bytes | None) -> TelemetryEvent | Invalid:
    """Return a validated event, or an ``Invalid`` describing why it was rejected."""
    if raw is None:
        return Invalid("empty", "message has no value (tombstone)")
    if len(raw) > MAX_MESSAGE_BYTES:
        return Invalid("too_large", f"{len(raw)} bytes > {MAX_MESSAGE_BYTES}")
    try:
        return TelemetryEvent.model_validate_json(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first.get("loc", ())) or "<root>"
        kind = "malformed_json" if first.get("type") == "json_invalid" else "schema_violation"
        return Invalid(kind, f"{loc}: {first.get('msg', '')}"[:500])
