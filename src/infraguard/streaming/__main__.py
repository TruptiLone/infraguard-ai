"""Entry point: ``python -m infraguard.streaming`` (runs until stopped)."""

from __future__ import annotations

import os

from infraguard.common.kafka import spark_options
from infraguard.common.logging import configure_logging
from infraguard.common.settings import get_settings
from infraguard.streaming.features_job import JobConfig, build_spark, start_queries


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    spark = build_spark(master=os.environ.get("SPARK_MASTER", "local[*]"))
    spark.sparkContext.setLogLevel("WARN")
    cfg = JobConfig(
        kafka_bootstrap=settings.kafka_bootstrap_servers,
        topic=settings.topic_telemetry_raw,
        checkpoint_dir=os.environ.get("INFRAGUARD_CHECKPOINT_DIR", "/data/checkpoints"),
        parquet_dir=os.environ.get("INFRAGUARD_PARQUET_DIR", "/data/raw-parquet"),
        db_conninfo=settings.database_url,
        db_password=settings.database_password.get_secret_value() or None,
        kafka_options=spark_options(settings),
    )
    start_queries(spark, cfg)
    spark.streams.awaitAnyTermination()  # any query failing stops the job: fail loudly
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
