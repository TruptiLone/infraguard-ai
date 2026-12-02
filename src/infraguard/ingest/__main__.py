"""Entry point: ``python -m infraguard.ingest``."""

from __future__ import annotations

import signal
from types import FrameType

from confluent_kafka import Consumer, Producer
from prometheus_client import start_http_server

from infraguard.common.db import connect
from infraguard.common.logging import configure_logging
from infraguard.common.settings import get_settings
from infraguard.ingest.service import IngestService


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    start_http_server(settings.metrics_port)
    consumer = Consumer(
        {
            "bootstrap.servers": settings.kafka_bootstrap_servers,
            "group.id": settings.ingest_group_id,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe([settings.topic_telemetry_raw])
    producer = Producer(
        {
            "bootstrap.servers": settings.kafka_bootstrap_servers,
            "enable.idempotence": True,
            "acks": "all",
        }
    )
    with connect(settings) as conn:
        service = IngestService(
            consumer=consumer,
            dlq_producer=producer,
            conn=conn,
            dlq_topic=settings.topic_invalid,
            batch_size=settings.ingest_batch_size,
        )

        def _shutdown(signum: int, frame: FrameType | None) -> None:
            service.stop()

        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
        try:
            service.run()
        finally:
            consumer.close()
            producer.flush(10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
