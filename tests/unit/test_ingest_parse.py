import json
from datetime import UTC, datetime

from infraguard.ingest.parse import MAX_MESSAGE_BYTES, Invalid, parse_message
from infraguard.schemas import MetricType, TelemetryEvent


def good_event() -> TelemetryEvent:
    return TelemetryEvent(
        source="simulator",
        device_id="leaf-01",
        site_id="dc-east",
        event_time=datetime(2026, 1, 1, tzinfo=UTC),
        metric_name="cpu_utilization",
        metric_type=MetricType.GAUGE,
        value=12.5,
        unit="percent",
    )


def test_valid_event_parses() -> None:
    event = good_event()
    assert parse_message(event.to_json_bytes()) == event


def test_tombstone_is_invalid() -> None:
    assert parse_message(None) == Invalid("empty", "message has no value (tombstone)")


def test_garbage_is_malformed_json() -> None:
    result = parse_message(b"{not json")
    assert isinstance(result, Invalid)
    assert result.reason == "malformed_json"


def test_schema_violation_names_the_field() -> None:
    payload = json.loads(good_event().to_json_bytes())
    payload["metric_type"] = "histogram"
    result = parse_message(json.dumps(payload).encode())
    assert isinstance(result, Invalid)
    assert result.reason == "schema_violation"
    assert "metric_type" in result.detail


def test_oversized_message_rejected_before_parsing() -> None:
    result = parse_message(b" " * (MAX_MESSAGE_BYTES + 1))
    assert isinstance(result, Invalid)
    assert result.reason == "too_large"
