# ADR-008: Parquet files for raw history; object storage deferred

- Status: accepted
- Date: 2026-12-02
- Milestone: M3

## Context
TimescaleDB holds recent raw data and features for queries. Model training (M5) and
re-computing features after a logic change need the full raw history in a format that
analytics tools read efficiently, without loading the operational database.

## Options considered
1. **Parquet on local disk**, written by the Spark job, partitioned by `source` and
   `event_date`.
2. **Parquet on MinIO (S3 API)** from day one.
3. **A table format (Delta Lake, Apache Iceberg)** on top of Parquet.
4. **Keep everything in TimescaleDB** and export when needed.

## Decision
Option 1 now. The Spark file sink is exactly-once on its own (it records committed files in
its checkpoint `_spark_metadata`), and partitioning by date lets readers skip days.
Moving to MinIO or S3 later is a path change (`s3a://...`) plus credentials.

## Consequences
- Only Spark (or a reader that understands `_spark_metadata`) sees a consistent view while the
  job is writing; plain readers may see uncommitted files after a crash.
- Many small files at low volume. Compaction is a later concern.
- No schema evolution or time travel; Iceberg or Delta is reconsidered if M5 needs them.

## How we would know this was wrong
Training jobs need to read the archive from outside the Spark job's host, or small-file
counts slow reads noticeably. Then MinIO plus a table format move forward.
