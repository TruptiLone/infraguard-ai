from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from infraguard.schemas import MetricType, QualityFlag, TelemetryEvent, compute_event_id

T0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


def make(**overrides: Any) -> TelemetryEvent:
    fields: dict[str, Any] = {
        "source": "simulator",
        "device_id": "leaf-01",
        "site_id": "dc-east",
        "component_id": "Ethernet1",
        "event_time": T0,
        "metric_name": "interface_crc_errors",
        "metric_type": MetricType.COUNTER,
        "value": 27,
        "unit": "errors",
    }
    fields.update(overrides)
    return TelemetryEvent(**fields)


class TestEventId:
    def test_is_computed_when_omitted(self) -> None:
        assert len(make().event_id) == 32

    def test_same_identity_same_id(self) -> None:
        assert make().event_id == make().event_id

    def test_value_does_not_change_id(self) -> None:
        assert make(value=27).event_id == make(value=30).event_id

    @pytest.mark.parametrize(
        ("field", "new"),
        [
            ("device_id", "leaf-02"),
            ("component_id", "Ethernet2"),
            ("metric_name", "interface_in_octets"),
            ("source", "cisco-replay"),
            ("event_time", T0 + timedelta(seconds=10)),
        ],
    )
    def test_identity_fields_change_id(self, field: str, new: Any) -> None:
        assert make(**{field: new}).event_id != make().event_id

    def test_equivalent_time_zones_give_same_id(self) -> None:
        plus_two = timezone(timedelta(hours=2))
        assert make(event_time=T0.astimezone(plus_two)).event_id == make().event_id

    def test_tampered_id_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="event_id does not match"):
            make(event_id="0" * 32)

    def test_supplied_correct_id_is_accepted(self) -> None:
        good = compute_event_id(
            source="simulator",
            device_id="leaf-01",
            component_id="Ethernet1",
            metric_name="interface_crc_errors",
            event_time=T0,
        )
        assert make(event_id=good).event_id == good


class TestValidation:
    def test_naive_timestamp_rejected(self) -> None:
        with pytest.raises(ValidationError, match="timezone-aware"):
            make(event_time=datetime(2026, 1, 1, 10, 0))

    def test_time_normalised_to_utc(self) -> None:
        plus_two = timezone(timedelta(hours=2))
        assert make(event_time=T0.astimezone(plus_two)).event_time.utcoffset() == timedelta(0)

    def test_negative_counter_rejected(self) -> None:
        with pytest.raises(ValidationError, match="counter values cannot be negative"):
            make(value=-1)

    def test_negative_gauge_allowed(self) -> None:
        event = make(
            metric_name="optical_rx_power", metric_type=MetricType.GAUGE, value=-3.2, unit="dBm"
        )
        assert event.value == -3.2

    @pytest.mark.parametrize("bad", [float("nan"), float("inf")])
    def test_non_finite_rejected(self, bad: float) -> None:
        with pytest.raises(ValidationError, match="finite"):
            make(value=bad)

    def test_missing_value_needs_flag(self) -> None:
        with pytest.raises(ValidationError, match="missing"):
            make(value=None)

    def test_missing_value_with_flag_ok(self) -> None:
        event = make(value=None, quality_flags={QualityFlag.MISSING})
        assert event.value is None

    def test_unknown_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make(colour="red")

    def test_bad_identifier_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make(device_id="leaf 01; DROP TABLE")

    def test_future_schema_version_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make(schema_version=2)


class TestSerialisation:
    def test_json_round_trip_keeps_id(self) -> None:
        event = make()
        again = TelemetryEvent.model_validate_json(event.to_json_bytes())
        assert again == event

    def test_partition_key_is_device(self) -> None:
        assert make().to_kafka_key() == b"leaf-01"
