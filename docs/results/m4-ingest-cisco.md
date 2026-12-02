# M4 results: ingest throughput on the Cisco port-flap data

Produced by `benchmarks/ingest_cisco_throughput.py` on 2026-12-02. Machine: x86_64, 4 vCPUs. Single Kafka broker, one ingest worker (batch size 500, one row per INSERT), TimescaleDB, all in Docker on the same host.

| Measure | Value |
|---|---:|
| Events replayed (event-time order) | 8,039,477 |
| Devices | 15 |
| Publish to Kafka | 161.6 s (49,755 events/s) |
| Publish start to last row in TimescaleDB | 2449.8 s |
| End-to-end ingest throughput | 3,282 events/s |
| Batches committed | 16,114 |
| Batch latency, poll to commit (p50 / p99) | 175 / 249 ms |
| Peak consumer lag (sampled every 5 s) | 7,677,722 messages |

Batch percentiles come from the Prometheus histogram, so they are bucket estimates.
