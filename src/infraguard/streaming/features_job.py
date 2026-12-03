"""Spark Structured Streaming job: Kafka telemetry -> features, 1-minute rollups, Parquet.

Three independent streaming queries read ``fleet.telemetry.raw``, each with its own checkpoint:

1. **features**: per-series state (``applyInPandasWithState``) computes counter-reset-aware
   rates, EWMA and z-scores using :mod:`infraguard.features.series`, then upserts into the
   ``features`` hypertable.
2. **rollups**: event-time tumbling 1-minute windows with a watermark; a window is written
   once the watermark passes its end (append mode), so late data inside the allowed lateness
   is included and data later than that is dropped.
3. **raw-parquet**: the validated events as Parquet, partitioned by source and date, for
   offline training and replay (ADR-008).

Restarting the job resumes from the checkpoints: Kafka offsets and per-series state are both
restored, and the idempotent sinks absorb any re-run micro-batch.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F  # noqa: N812 - Spark convention
from pyspark.sql.streaming.query import StreamingQuery
from pyspark.sql.streaming.state import GroupState, GroupStateTimeout
from pyspark.sql.types import (
    ArrayType,
    DoubleType,
    IntegerType,
    LongType,
    StringType,
    StructField,
    StructType,
    TimestampType,
)

from infraguard.features.series import FEATURE_VERSION, FeatureConfig, Sample, SeriesState, run
from infraguard.streaming.sinks import write_features, write_rollups

log = logging.getLogger(__name__)

DEFAULT_FEATURES = FeatureConfig()

KAFKA_PACKAGE = "org.apache.spark:spark-sql-kafka-0-10_2.13:4.0.1"

# Apache Arrow (used by applyInPandasWithState) needs these on Java 17+.
JAVA_OPTS = (
    "-Dio.netty.tryReflectionSetAccessible=true "
    "--add-opens=java.base/java.nio=ALL-UNNAMED "
    "--add-opens=java.base/sun.nio.ch=ALL-UNNAMED"
)

EVENT_JSON_SCHEMA = StructType(
    [
        StructField("schema_version", IntegerType()),
        StructField("event_id", StringType()),
        StructField("source", StringType()),
        StructField("device_id", StringType()),
        StructField("site_id", StringType()),
        StructField("component_id", StringType()),
        StructField("event_time", StringType()),
        StructField("boot_id", StringType()),
        StructField("metric_name", StringType()),
        StructField("metric_type", StringType()),
        StructField("value", DoubleType()),
        StructField("unit", StringType()),
    ]
)

FEATURE_SCHEMA = StructType(
    [
        StructField("event_time", TimestampType()),
        StructField("feature_id", StringType()),
        StructField("source_event_id", StringType()),
        StructField("device_id", StringType()),
        StructField("component_id", StringType()),
        StructField("metric_name", StringType()),
        StructField("value", DoubleType()),
        StructField("ewma", DoubleType()),
        StructField("ewm_std", DoubleType()),
        StructField("zscore", DoubleType()),
        StructField("flags", ArrayType(StringType())),
    ]
)

# Per-series state kept by Spark between micro-batches (and in the checkpoint).
STATE_SCHEMA = StructType(
    [
        StructField("last_time_us", LongType()),
        StructField("last_raw", DoubleType()),
        StructField("last_boot_id", StringType()),
        StructField("ewma", DoubleType()),
        StructField("ewm_var", DoubleType()),
        StructField("n", LongType()),
        StructField("dropped_late", LongType()),
    ]
)


@dataclass(frozen=True, slots=True)
class JobConfig:
    kafka_bootstrap: str
    topic: str
    checkpoint_dir: str
    parquet_dir: str
    db_conninfo: str
    db_password: str | None
    watermark: str = "2 minutes"
    idle_series_timeout: timedelta = timedelta(minutes=30)
    starting_offsets: str = "earliest"
    max_offsets_per_trigger: int = 200_000
    # TLS and SASL for the Kafka source (``infraguard.common.kafka.spark_options``).
    kafka_options: Mapping[str, str] = field(default_factory=dict)


def build_spark(app_name: str = "infraguard-features", master: str = "local[*]") -> SparkSession:
    return (
        SparkSession.builder.appName(app_name)
        .master(master)
        .config("spark.jars.packages", KAFKA_PACKAGE)
        .config("spark.driver.extraJavaOptions", JAVA_OPTS)
        .config("spark.executor.extraJavaOptions", JAVA_OPTS)
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "6")  # = Kafka partitions locally
        .config("spark.sql.streaming.stateStore.stateSchemaCheck", "true")
        .getOrCreate()
    )


def read_events(spark: SparkSession, cfg: JobConfig) -> DataFrame:
    raw = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
        .option("subscribe", cfg.topic)
        .option("startingOffsets", cfg.starting_offsets)
        .option("maxOffsetsPerTrigger", cfg.max_offsets_per_trigger)
        .options(**cfg.kafka_options)
        .load()
    )
    parsed = raw.select(F.from_json(F.col("value").cast("string"), EVENT_JSON_SCHEMA).alias("e"))
    return (
        parsed.select("e.*")
        # Invalid messages are the ingest service's job (DLQ); here we only skip them.
        .where((F.col("schema_version") == 1) & F.col("event_id").isNotNull())
        .withColumn("event_time", F.to_timestamp("event_time"))
        .where(F.col("event_time").isNotNull())
    )


def _to_utc(ts: Any) -> datetime:
    t = pd.Timestamp(ts)
    return (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")).to_pydatetime()


def make_feature_fn(feature_cfg: FeatureConfig, idle_timeout: timedelta) -> Any:
    def fn(
        key: tuple[str, str, str], pdfs: Iterator[pd.DataFrame], state: GroupState
    ) -> Iterator[pd.DataFrame]:
        device_id, component_id, metric_name = key
        if state.hasTimedOut:
            state.remove()  # series silent for idle_timeout: free its memory
            return
        if state.exists:
            (last_us, last_raw, last_boot, ewma, ewm_var, n, dropped) = state.get
            current = SeriesState(
                last_time=None
                if last_us is None
                else datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=last_us),
                last_raw=last_raw,
                last_boot_id=last_boot,
                ewma=ewma,
                ewm_var=ewm_var or 0.0,
                n=n or 0,
                dropped_late=dropped or 0,
            )
        else:
            current = SeriesState()

        samples: list[Sample] = []
        for pdf in pdfs:
            for r in pdf.to_dict("records"):
                value = None if pd.isna(r["value"]) else float(r["value"])
                samples.append(
                    Sample(
                        event_id=str(r["event_id"]),
                        event_time=_to_utc(r["event_time"]),
                        value=value,
                        is_counter=r["metric_type"] == "counter",
                        boot_id=None if pd.isna(r["boot_id"]) else str(r["boot_id"]),
                    )
                )
        new_state, rows = run(current, samples, feature_cfg)

        last_us = (
            None
            if new_state.last_time is None
            else int(
                (new_state.last_time - datetime(1970, 1, 1, tzinfo=UTC)) / timedelta(microseconds=1)
            )
        )
        state.update(
            (
                last_us,
                new_state.last_raw,
                new_state.last_boot_id,
                new_state.ewma,
                new_state.ewm_var,
                new_state.n,
                new_state.dropped_late,
            )
        )
        if last_us is not None:
            deadline_ms = last_us // 1000 + int(idle_timeout.total_seconds() * 1000)
            state.setTimeoutTimestamp(max(deadline_ms, state.getCurrentWatermarkMs() + 1))

        if rows:
            yield pd.DataFrame(
                {
                    "event_time": [r.event_time.replace(tzinfo=None) for r in rows],
                    "feature_id": [r.feature_id for r in rows],
                    "source_event_id": [r.source_event_id for r in rows],
                    "device_id": device_id,
                    "component_id": None if component_id == "" else component_id,
                    "metric_name": metric_name,
                    "value": [r.value for r in rows],
                    "ewma": [r.ewma for r in rows],
                    "ewm_std": [r.ewm_std for r in rows],
                    "zscore": [r.zscore for r in rows],
                    "flags": [list(r.flags) for r in rows],
                }
            )

    return fn


def feature_stream(events: DataFrame, cfg: JobConfig, feature_cfg: FeatureConfig) -> DataFrame:
    return (
        events.withWatermark("event_time", cfg.watermark)
        .withColumn("component_key", F.coalesce("component_id", F.lit("")))
        .groupBy("device_id", "component_key", "metric_name")
        .applyInPandasWithState(
            make_feature_fn(feature_cfg, cfg.idle_series_timeout),
            outputStructType=FEATURE_SCHEMA,
            stateStructType=STATE_SCHEMA,
            outputMode="append",
            timeoutConf=GroupStateTimeout.EventTimeTimeout,
        )
    )


def rollup_stream(events: DataFrame, cfg: JobConfig) -> DataFrame:
    return (
        events.withWatermark("event_time", cfg.watermark)
        .groupBy(
            F.window("event_time", "1 minute"),
            "device_id",
            F.coalesce("component_id", F.lit("")).alias("component_id"),
            "metric_name",
        )
        .agg(
            F.count("value").alias("samples"),
            F.avg("value").alias("avg_value"),
            F.min("value").alias("min_value"),
            F.max("value").alias("max_value"),
        )
        .select(F.col("window.start").alias("bucket"), "*")
        .drop("window")
    )


def start_queries(
    spark: SparkSession,
    cfg: JobConfig,
    feature_cfg: FeatureConfig = DEFAULT_FEATURES,
    *,
    available_now: bool = False,
) -> list[StreamingQuery]:
    events = read_events(spark, cfg)
    conninfo, password = cfg.db_conninfo, cfg.db_password

    def features_batch(df: DataFrame, batch_id: int) -> None:
        cols = [
            "event_time",
            "feature_id",
            "source_event_id",
            "device_id",
            "component_id",
            "metric_name",
            "value",
            "ewma",
            "ewm_std",
            "zscore",
            "flags",
        ]

        def part(rows: Iterator[Any]) -> None:
            write_features(
                conninfo,
                password,
                (
                    (r.event_time.replace(tzinfo=UTC), *(r[c] for c in cols[1:]), FEATURE_VERSION)
                    for r in rows
                ),
            )

        df.select(*cols).foreachPartition(part)

    def rollups_batch(df: DataFrame, batch_id: int) -> None:
        def part(rows: Iterator[Any]) -> None:
            write_rollups(
                conninfo,
                password,
                (
                    (
                        r.bucket.replace(tzinfo=UTC),
                        r.device_id,
                        r.component_id,
                        r.metric_name,
                        r.samples,
                        r.avg_value,
                        r.min_value,
                        r.max_value,
                    )
                    for r in rows
                ),
            )

        df.foreachPartition(part)

    def trig(w: Any) -> Any:
        return (
            w.trigger(availableNow=True) if available_now else w.trigger(processingTime="5 seconds")
        )

    q1 = trig(
        feature_stream(events, cfg, feature_cfg)
        .writeStream.queryName("features")
        .option("checkpointLocation", f"{cfg.checkpoint_dir}/features")
        .outputMode("append")
        .foreachBatch(features_batch)
    ).start()
    q2 = trig(
        rollup_stream(events, cfg)
        .writeStream.queryName("rollups")
        .option("checkpointLocation", f"{cfg.checkpoint_dir}/rollups")
        .outputMode("append")
        .foreachBatch(rollups_batch)
    ).start()
    q3 = trig(
        events.withColumn("event_date", F.to_date("event_time"))
        .writeStream.queryName("raw-parquet")
        .format("parquet")
        .option("path", cfg.parquet_dir)
        .option("checkpointLocation", f"{cfg.checkpoint_dir}/raw-parquet")
        .partitionBy("source", "event_date")
        .outputMode("append")
    ).start()
    return [q1, q2, q3]
