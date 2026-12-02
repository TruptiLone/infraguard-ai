"""End-to-end: simulator -> Kafka -> IngestService -> TimescaleDB, including failure cases."""

from __future__ import annotations

import time
import uuid
from typing import Any

import psycopg
import pytest
from confluent_kafka import Consumer, Producer
from prometheus_client import REGISTRY

from infraguard.common.settings import Settings
from infraguard.ingest.service import IngestService
from infraguard.simulator import Simulator, build_leaf_spine
from infraguard.simulator.__main__ import demo_scenarios, publish_to_kafka

pytestmark = pytest.mark.integration

STEPS = 30


def sim_events() -> list[Any]:
    return list(Simulator(build_leaf_spine(), scenarios=demo_scenarios()).events(STEPS))


def make_consumer(settings: Settings, topic: str, group: str) -> Consumer:
    c = Consumer(
        {
            "bootstrap.servers": settings.kafka_bootstrap_servers,
            "group.id": group,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
        }
    )
    c.subscribe([topic])
    return c


def make_service(
    settings: Settings, conn: psycopg.Connection[Any], topic: str, group: str, dlq: str
) -> IngestService:
    return IngestService(
        consumer=make_consumer(settings, topic, group),
        dlq_producer=Producer(
            {"bootstrap.servers": settings.kafka_bootstrap_servers, "acks": "all"}
        ),
        conn=conn,
        dlq_topic=dlq,
        batch_size=200,
        poll_timeout=1.0,
    )


def drain(service: IngestService, expected: int, timeout: float = 60) -> int:
    """Process batches until ``expected`` messages were received; returns rows inserted."""
    received = inserted = 0
    deadline = time.monotonic() + timeout
    while received < expected:
        assert time.monotonic() < deadline, f"only received {received}/{expected}"
        result = service.process_batch()
        received += result.received
        inserted += result.inserted
    return inserted


def process_until_failure(service: IngestService, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        service.process_batch()
    raise AssertionError("expected the service to fail")


def count(conn: psycopg.Connection[Any], sql: str) -> int:
    row = conn.execute(sql).fetchone()
    assert row is not None
    return int(row[0])


def read_all(settings: Settings, topic: str, expected: int) -> list[Any]:
    c = make_consumer(settings, topic, f"reader-{uuid.uuid4()}")
    out: list[Any] = []
    deadline = time.monotonic() + 30
    while len(out) < expected and time.monotonic() < deadline:
        out.extend(m for m in c.consume(100, 1.0) if not m.error())
    c.close()
    return out


@pytest.fixture
def topics() -> tuple[str, str]:
    suffix = uuid.uuid4().hex[:8]
    return f"raw-{suffix}", f"invalid-{suffix}"


def test_events_land_in_timescale_and_bad_ones_in_dlq(
    migrated: Settings, conn: psycopg.Connection[Any], topics: tuple[str, str]
) -> None:
    raw, dlq = topics
    events = sim_events()
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, raw)
    bad = Producer({"bootstrap.servers": migrated.kafka_bootstrap_servers})
    bad.produce(raw, value=b"{not json", key=b"leaf-01")
    bad.produce(raw, value=b'{"schema_version": 99}', key=b"leaf-01")
    bad.flush(10)

    inserted = drain(make_service(migrated, conn, raw, "g1", dlq), len(events) + 2)

    assert inserted == len(events)
    assert count(conn, "SELECT count(*) FROM metrics") == len(events)
    assert count(conn, "SELECT count(*) FROM devices") == 10
    dead = read_all(migrated, dlq, 2)
    reasons = sorted(dict(m.headers())["reason"].decode() for m in dead)
    assert reasons == ["malformed_json", "schema_violation"]


def test_replaying_the_same_events_creates_no_duplicates(
    migrated: Settings, conn: psycopg.Connection[Any], topics: tuple[str, str]
) -> None:
    raw, dlq = topics
    events = sim_events()
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, raw)
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, raw)  # full replay

    inserted = drain(make_service(migrated, conn, raw, "g1", dlq), 2 * len(events))

    assert inserted == len(events)
    assert count(conn, "SELECT count(*) FROM metrics") == len(events)


def test_crash_after_db_commit_before_offset_commit_is_safe(
    migrated: Settings, conn: psycopg.Connection[Any], topics: tuple[str, str]
) -> None:
    raw, dlq = topics
    events = sim_events()
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, raw)

    # Instance 1 writes a batch to the DB, then "crashes" before committing offsets.
    crashing = make_service(migrated, conn, raw, "g-crash", dlq)

    real_consumer = crashing.consumer

    class CrashBeforeCommit:
        """Delegates to the real consumer but dies where the offset commit would happen."""

        def consume(self, num_messages: int = 1, timeout: float = -1) -> list[Any]:
            return real_consumer.consume(num_messages, timeout)

        def commit(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("simulated crash before offset commit")

    crashing.consumer = CrashBeforeCommit()  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="simulated crash"):
        process_until_failure(crashing)  # first non-empty batch writes, then fails to commit
    written_before_crash = count(conn, "SELECT count(*) FROM metrics")
    assert written_before_crash > 0
    real_consumer.close()

    # Instance 2 in the same group re-receives that uncommitted batch, plus the rest.
    inserted = drain(make_service(migrated, conn, raw, "g-crash", dlq), len(events))

    assert count(conn, "SELECT count(*) FROM metrics") == len(events)
    assert inserted == len(events) - written_before_crash  # re-delivered rows were no-ops


def test_cisco_dataset_replay_flows_through_ingest(
    migrated: Settings, conn: psycopg.Connection[Any], topics: tuple[str, str]
) -> None:
    from pathlib import Path

    from infraguard.collectors.cisco_ie import CiscoTelemetryReplay

    raw, dlq = topics
    fixture = Path(__file__).parents[1] / "fixtures" / "cisco_portflap_sample.csv"
    events = list(CiscoTelemetryReplay(fixture).events())
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, raw)

    inserted = drain(make_service(migrated, conn, raw, "g-cisco", dlq), len(events))

    assert inserted == len(events)
    assert count(conn, "SELECT count(DISTINCT device_id) FROM metrics") == 2
    assert count(conn, "SELECT count(*) FROM metrics WHERE source <> 'cisco-ie-portflap'") == 0


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_ingest_exports_prometheus_metrics(
    migrated: Settings, conn: psycopg.Connection[Any], topics: tuple[str, str]
) -> None:
    raw, dlq = topics
    events = sim_events()
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, raw)
    bad = Producer({"bootstrap.servers": migrated.kafka_bootstrap_servers})
    bad.produce(raw, value=b"{not json", key=b"leaf-01")
    bad.flush(10)
    before_valid = metric("infraguard_ingest_messages_total", outcome="valid")
    before_invalid = metric("infraguard_ingest_messages_total", outcome="invalid")
    before_batches = metric("infraguard_ingest_batch_seconds_count")

    service = make_service(migrated, conn, raw, "g-metrics", dlq)
    drain(service, len(events) + 1)

    assert metric("infraguard_ingest_messages_total", outcome="valid") - before_valid == len(events)
    assert metric("infraguard_ingest_messages_total", outcome="invalid") - before_invalid == 1
    assert metric("infraguard_ingest_batch_seconds_count") > before_batches
    # Everything consumed and committed: the next lag sample is zero.
    service._last_lag_sample = 0.0
    service._sample_lag()
    assert metric("infraguard_ingest_consumer_lag_messages") == 0
