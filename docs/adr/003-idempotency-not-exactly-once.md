# ADR-003: Idempotent writes with deterministic IDs, not end-to-end exactly-once

- Status: accepted
- Date: 2026-12-02
- Milestone: M1

## Context
Telemetry will be replayed (dataset replays, consumer restarts, Kafka rebalances, collector
failover). Kafka's exactly-once semantics cover Kafka-to-Kafka transactions; they do not
extend to an external database. Spark checkpoints alone do not prevent duplicate writes to
PostgreSQL either.

## Options considered
1. **At-least-once delivery + idempotent sink.** Each event has a deterministic `event_id`
   derived from its identity (source, device, component, metric, UTC event time). The
   database has a unique constraint on it and writes use `INSERT ... ON CONFLICT DO NOTHING`.
   Offsets are committed only after the database transaction commits.
2. **Kafka transactions + transactional outbox.** Stronger, but complex, and still needs an
   idempotent sink for the database step.
3. **At-most-once (commit offsets before writing).** Simple, but a crash loses data silently.

## Decision
Option 1. A crash between the DB commit and the offset commit causes a re-delivery, which the
unique constraint absorbs. We test this explicitly (crash-after-commit test in M1).

## Consequences
- `value` is excluded from the ID: a re-sent event with a different value for the same
  identity is a conflict. In M1 the first write wins; later we flag it with the `duplicate`
  quality flag and count it in a metric.
- Every new sink must have its own uniqueness key. This becomes a review checklist item.

## How we would know this was wrong
Duplicate rows appear in tests or the conflict-rate metric shows legitimate distinct
measurements colliding on the same ID (for example two samples in the same microsecond).
