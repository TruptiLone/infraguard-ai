# ADR-002: TimescaleDB (PostgreSQL) for recent metrics and relational state

- Status: accepted
- Date: 2026-12-02
- Milestone: M1

## Context
We store high-volume time-stamped metrics *and* relational data (devices, topology, incidents,
config snapshots) that must be joined and updated transactionally.

## Options considered
1. **TimescaleDB** (PostgreSQL extension): hypertables chunked by time, compression,
   retention policies, continuous aggregates, plus full SQL, joins, constraints, transactions.
2. **InfluxDB / Prometheus TSDB**: excellent for metrics, poor for relational state, joins and
   uniqueness constraints; we would need a second database anyway.
3. **MongoDB**: flexible documents, but no native time partitioning advantage here and weaker
   relational integrity.

## Decision
TimescaleDB for both. The `metrics` hypertable uses 1-day chunks. A unique index on
`(event_id, event_time)` enforces idempotency (ADR-003). Long-term raw history goes to Parquet
on object storage in M3 (ADR-008), not into SQL forever.

## Consequences
- One database to operate; SQL skills apply everywhere.
- Unique indexes on hypertables must include the time column.
- Managed AWS RDS does not offer the Timescale extension; M10 must use self-managed or a
  compatible provider.

## How we would know this was wrong
Write throughput at the target workload saturates a single node in M10 benchmarks, or query
patterns turn out to be key-value only.
