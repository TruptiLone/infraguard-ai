# M3 results: Spark feature job on the Cisco port-flap data

Produced by `benchmarks/spark_cisco_features.py` on 2026-12-02. Devices: leaf3, spine2. Machine: x86_64, 4 vCPUs, Spark master `local[4]`, single Kafka broker and TimescaleDB in Docker on the same host.

## Volume and timing

| Measure | Value |
|---|---:|
| Events replayed into Kafka | 947,416 |
| Kafka publish time | 4.0 s (234,697 events/s) |
| Spark run time, all three queries (incl. JVM start) | 111.6 s |
| End-to-end Spark throughput | 8,489 events/s |
| Feature rows written | 947,416 |
| 1-minute rollup rows written | 84,895 |
| Feature flags | first_sample 822 |
| Publish order | event time |
| Rows dropped by watermark, `features` query | 0 |
| Rows dropped by watermark, `rollups` query | 0 |

This is a batch catch-up run (`availableNow`), not a sustained streaming benchmark.

## Labelled events: first alert on the input byte rate

| Event | Device / port | Labelled start (UTC) | First z < -4 | Delay | First rate < 10% of EWMA | Delay |
|---|---|---|---|---:|---|---:|
| pf-1 transceiver_pull | spine2 HundredGigE0/0/0/8 | 17:15 | 17:15:06 | +7 s | 17:15:06 | +7 s |
| pf-2 transceiver_pull | leaf3 HundredGigE0/0/0/8 | 17:21 | none | no alert | 17:21:11 | +12 s |
| pf-3 admin_down | spine2 HundredGigE0/0/0/8 | 17:28 | none | no alert | 17:27:25 | -34 s |
| pf-4 admin_down | leaf3 HundredGigE0/0/0/8 | 17:35 | none | no alert | 17:34:24 | -35 s |
| pf-5 fiber_pull | leaf3 HundredGigE0/0/0/30 | 17:43 | none | no alert | 17:46:14 | +194 s |

## Alert volume over the whole run (input byte rate, all interfaces)

| Rule | Samples flagged | Interfaces flagged |
|---|---:|---:|
| abs(z) >= 4 | 470 | 54 of 68 |
| rate < 10% of EWMA | 1,669 | 53 of 68 |

Labels cover 2 interfaces per event (both ends of one link), so any flag elsewhere is unlabelled: a real side effect, normal variability, or noise. This run does not tell them apart.
