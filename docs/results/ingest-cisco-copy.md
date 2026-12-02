# Ingest throughput on the Cisco port-flap data (COPY writes)

Produced by `benchmarks/ingest_cisco_throughput.py` on 2026-12-02. Machine: x86_64, 4 vCPUs. Single Kafka broker, one ingest worker (batch size 500, COPY into a staging table then one INSERT ... SELECT per batch), TimescaleDB, all in Docker on the same host.

| Measure | Value |
|---|---:|
| Events replayed (event-time order) | 8,039,477 |
| Devices | 15 |
| Publish to Kafka | 157.9 s (50,914 events/s) |
| Publish start to last row in TimescaleDB | 490.1 s |
| End-to-end ingest throughput | 16,405 events/s |
| Batches committed | 16,195 |
| Batch latency, poll to commit (p50 / p99) | 28 / 54 ms |
| Peak consumer lag (sampled every 5 s) | 6,250,722 messages |

Batch percentiles come from the Prometheus histogram, so they are bucket estimates.

## Compared with one INSERT per row

Same machine, data, batch size and benchmark script; only the write path changed. The earlier run is in [m4-ingest-cisco.md](m4-ingest-cisco.md).

| Measure | One INSERT per row | COPY + INSERT ... SELECT |
|---|---:|---:|
| End-to-end ingest throughput | 3,282 events/s | 16,405 events/s |
| Batch latency p50 / p99 | 175 / 249 ms | 28 / 54 ms |
| Publish start to last row | 2,449.8 s | 490.1 s |
| Multiple of the lab's real-time rate (~2,230 events/s) | 1.5x | 7.4x |
