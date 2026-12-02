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
from dataclasses import dataclass
from typing import Any

import psycopg
from confluent_kafka import Consumer, Producer

from infraguard.ingest.parse import Invalid, parse_message
from infraguard.ingest.repository import write_batch
from infraguard.schemas import TelemetryEvent

log = logging.getLogger(__name__)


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

    def stop(self) -> None:
        self._stop.set()

    def process_batch(self) -> BatchResult:
        messages = self.consumer.consume(num_messages=self.batch_size, timeout=self.poll_timeout)
        result = BatchResult(received=len(messages))
        if not messages:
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
        log.info(
            "batch committed",
            extra={
                "fields": {
                    k: getattr(result, k) for k in ("received", "valid", "inserted", "invalid")
                }
            },
        )
        return result

    def run(self) -> None:
        while not self._stop.is_set():
            self.process_batch()
