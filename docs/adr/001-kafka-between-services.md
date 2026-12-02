# ADR-001: Kafka between telemetry producers and consumers

- Status: accepted
- Date: 2026-12-02
- Milestone: M1

## Context
Collectors produce telemetry continuously; consumers (ingest, Spark, ML, correlation) process
it at different speeds and sometimes fail. We need to absorb bursts, replay history after a
bug fix, and add new consumers without touching producers.

## Options considered
1. **Direct HTTP from collectors to the ingest service.** Simple, but a slow or down consumer
   pushes back on (or drops data from) every collector, and there is no replay.
2. **Kafka (KRaft mode).** Durable, partitioned log; each consumer group keeps its own offset;
   retention allows replay; per-key ordering within a partition.
3. **RabbitMQ / Redis Streams.** Good queues, but weaker replay and partitioned-throughput story
   for this workload, and less relevant to data-platform roles.

## Decision
Kafka in KRaft mode (no ZooKeeper). Topics are keyed by `device_id` so each device's samples
stay ordered (needed for counter-rate maths). Producers use `acks=all` and idempotence.
Locally one broker with replication factor 1; the replicated setup (3 brokers, RF 3,
`min.insync.replicas=2`) is exercised in M10.

## Consequences
- Another stateful system to run and monitor (consumer lag becomes a key SLI in M4).
- Ordering is per partition only, never global; cross-device logic must use event time.
- A single local broker is not a failure domain: durability claims wait for M10 tests.

## How we would know this was wrong
Measured end-to-end latency or operational cost dominates, with no use of replay or multiple
consumer groups.
