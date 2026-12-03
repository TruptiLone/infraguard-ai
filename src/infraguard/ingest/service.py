"""The ingest loop.

Ordering of side effects is the whole point of this module:

1. poll a batch from Kafka (auto-commit is OFF)
2. validate; invalid messages are produced to the DLQ topic with a reason header
3. write valid events in one DB transaction (idempotent)
4. flush the DLQ producer (wait for broker acks)
5. only then commit the Kafka offsets

A crash anywhere before step 5 means the batch is re-delivered. Step 3 is idempotent and DLQ
duplicates are harmless, so re-delivery never creates duplicate metric rows (at-least-once
delivery + idempotent sink = effectively-once *effects*).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
from confluent_kafka import Consumer, Producer
from prometheus_client import Counter, Gauge, Histogram

from infraguard.common.heartbeat import beat
from infraguard.ingest.parse import Invalid, parse_message
from infraguard.ingest.repository import write_batch
from infraguard.schemas import TelemetryEvent

log = logging.getLogger(__name__)

MESSAGES = Counter(
    "infraguard_ingest_messages_total", "Kafka messages processed", ["outcome"]
)  # outcome: valid | invalid
ROWS_INSERTED = Counter(
    "infraguard_ingest_rows_inserted_total", "Metric rows newly inserted (duplicates excluded)"
)
BATCH_SECONDS = Histogram(
    "infraguard_ingest_batch_seconds",
    "Time from poll to offset commit for one batch",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
EVENT_DELAY = Histogram(
    "infraguard_ingest_event_delay_seconds",
    "Commit time minus device event time, newest event per batch (end-to-end freshness)",
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300, 3600),
)
CONSUMER_LAG = Gauge(
    "infraguard_ingest_consumer_lag_messages",
    "Messages behind the end of the topic, summed over partitions",
)
LAG_SAMPLE_EVERY_S = 5.0


@dataclass
class BatchResult:
    received: int = 0
    valid: int = 0
    inserted: int = 0
    invalid: int = 0


class IngestService:
    def __init__(
        self,
        *,
        consumer: Consumer,
        dlq_producer: Producer,
        conn: psycopg.Connection[Any],
        dlq_topic: str,
        batch_size: int = 500,
        poll_timeout: float = 1.0,
    ) -> None:
        self.consumer = consumer
        self.dlq = dlq_producer
        self.conn = conn
        self.dlq_topic = dlq_topic
        self.batch_size = batch_size
        self.poll_timeout = poll_timeout
        self._stop = threading.Event()
        self._last_lag_sample = 0.0

    def stop(self) -> None:
        self._stop.set()

    def process_batch(self) -> BatchResult:
        messages = self.consumer.consume(num_messages=self.batch_size, timeout=self.poll_timeout)
        started = time.perf_counter()
        result = BatchResult(received=len(messages))
        if not messages:
            self._sample_lag()
            return result

        valid: list[TelemetryEvent] = []
        for msg in messages:
            if msg.error():
                # Partition EOF and similar are informational; real errors raise in consume().
                log.warning("kafka message error", extra={"fields": {"error": str(msg.error())}})
                continue
            parsed = parse_message(msg.value())
            if isinstance(parsed, Invalid):
                result.invalid += 1
                self.dlq.produce(
                    self.dlq_topic,
                    value=msg.value(),
                    key=msg.key(),
                    headers=[
                        ("reason", parsed.reason.encode()),
                        ("detail", parsed.detail.encode()),
                        ("source_topic", (msg.topic() or "").encode()),
                        ("source_partition", str(msg.partition()).encode()),
                        ("source_offset", str(msg.offset()).encode()),
                    ],
                )
            else:
                valid.append(parsed)

        result.valid = len(valid)
        result.inserted = write_batch(self.conn, valid)
        remaining = self.dlq.flush(10.0)
        if remaining:
            raise RuntimeError(f"{remaining} DLQ messages not acknowledged; not committing offsets")
        self.consumer.commit(asynchronous=False)

        MESSAGES.labels("valid").inc(result.valid)
        MESSAGES.labels("invalid").inc(result.invalid)
        ROWS_INSERTED.inc(result.inserted)
        BATCH_SECONDS.observe(time.perf_counter() - started)
        if valid:
            newest = max(e.event_time for e in valid)
            EVENT_DELAY.observe(max((datetime.now(UTC) - newest).total_seconds(), 0.0))
        self._sample_lag()
        log.info(
            "batch committed",
            extra={
                "fields": {
                    k: getattr(result, k) for k in ("received", "valid", "inserted", "invalid")
                }
            },
        )
        return result

    def _sample_lag(self) -> None:
        """Lag = log end offset - our position, summed over assigned partitions.

        Asking the broker for watermarks is a round trip, so sample at most every few seconds.
        """
        now = time.monotonic()
        if now - self._last_lag_sample < LAG_SAMPLE_EVERY_S:
            return
        self._last_lag_sample = now
        try:
            assigned = self.consumer.assignment()
            if not assigned:
                return
            lag = 0
            for tp in self.consumer.position(assigned):
                _, high = self.consumer.get_watermark_offsets(tp, timeout=1.0)
                if tp.offset >= 0:
                    lag += max(high - tp.offset, 0)
                else:  # nothing consumed yet on this partition: all of it is lag
                    low, _ = self.consumer.get_watermark_offsets(tp, timeout=1.0)
                    lag += max(high - low, 0)
            CONSUMER_LAG.set(lag)
        except Exception:  # metrics must never break ingestion
            log.warning("could not sample consumer lag", exc_info=True)

    def run(self) -> None:
        while not self._stop.is_set():
            self.process_batch()
            beat()
