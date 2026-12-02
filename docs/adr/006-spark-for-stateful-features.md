# ADR-006: Spark Structured Streaming for stateful features, plain consumer for raw ingest

- Status: accepted
- Date: 2026-12-02
- Milestone: M3

## Context
M1 writes raw telemetry to TimescaleDB with a plain Kafka consumer. M3 needs per-series state
(previous counter value, EWMA mean and variance), 1-minute rollups, event-time handling for
late data, a raw history archive, and recovery from crashes without losing or duplicating
results. The Cisco replay produces about 950k events per hour for just two devices.

## Options considered
1. **Extend the plain Python consumer.** Keep state in memory or in Redis/PostgreSQL. Simple to
   run, but we would hand-build checkpointing, state recovery, watermarks and windowing.
2. **Spark Structured Streaming.** Built-in Kafka source with offset tracking in checkpoints,
   watermarks, windowed aggregation, and arbitrary per-key state
   (`applyInPandasWithState`) that is checkpointed with the offsets.
3. **Apache Flink (PyFlink).** Strongest event-time model and true record-at-a-time latency,
   but a second JVM cluster to operate and a thinner Python ecosystem.
4. **Kafka Streams / ksqlDB.** Kafka-native, but Java/SQL only for the stateful parts.

## Decision
Option 2 for features, rollups and the Parquet archive. The M1 consumer stays as the raw ingest
path: it is small, already tested, and keeps raw data flowing if the Spark job is down.

The per-series maths lives in plain Python (`infraguard.features.series`) with unit tests, and
Spark only calls it. That keeps the logic testable without a JVM and portable if we change
engines later.

## Consequences
- Java 17+ and about 2 GB RAM for the job; CI installs Temurin 21.
- Micro-batch latency (seconds), not milliseconds. Fine for health and anomaly signals at a
  5-10 s sampling cadence.
- Pinned versions matter: PySpark 4.0.1 with pyarrow < 20. PySpark 3.5 failed on Python 3.12
  (no `distutils`) and pyarrow 26 broke `applyInPandasWithState` batching.
- Two consumers read the same topic with different group semantics; their outputs are
  independent tables.

## How we would know this was wrong
The job cannot keep up with the topic at the M10 load test rate on the planned hardware, or
operating it (memory, JVM tuning, upgrades) costs more time than the features justify. Then
Flink or a Python stream library (for example Bytewax) would be re-evaluated.
