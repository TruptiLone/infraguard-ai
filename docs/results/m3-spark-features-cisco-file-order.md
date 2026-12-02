# M3 results: Spark feature job on the Cisco port-flap data

Produced by `benchmarks/spark_cisco_features.py` on 2026-12-02. Devices: leaf3, spine2. Machine: x86_64, 4 vCPUs, Spark master `local[4]`, single Kafka broker and TimescaleDB in Docker on the same host.

## Volume and timing

| Measure | Value |
|---|---:|
| Events replayed into Kafka | 947,416 |
| Kafka publish time | 3.8 s (250,314 events/s) |
| Spark run time, all three queries (incl. JVM start) | 68.9 s |
| End-to-end Spark throughput | 13,757 events/s |
| Feature rows written | 421,834 |
| 1-minute rollup rows written | 37,620 |
| Feature flags | first_sample 822, gap 816 |
| Publish order | CSV file order |
| Rows dropped by watermark, `features` query | 525,582 |
| Rows dropped by watermark, `rollups` query | 49,723 |

This is a batch catch-up run (`availableNow`), not a sustained streaming benchmark.

## Labelled events: first alert on the input byte rate

| Event | Device / port | Labelled start (UTC) | First z < -4 | Delay | First rate < 10% of EWMA | Delay |
|---|---|---|---|---:|---|---:|
| pf-1 transceiver_pull | spine2 HundredGigE0/0/0/8 | 17:15 | 17:15:06 | +7 s | 17:15:06 | +7 s |
| pf-2 transceiver_pull | leaf3 HundredGigE0/0/0/8 | 17:21 | none | no alert | 18:08:22 | +2842 s |
| pf-3 admin_down | spine2 HundredGigE0/0/0/8 | 17:28 | none | no alert | none | no alert |
| pf-4 admin_down | leaf3 HundredGigE0/0/0/8 | 17:35 | none | no alert | 18:08:22 | +2002 s |
| pf-5 fiber_pull | leaf3 HundredGigE0/0/0/30 | 17:43 | none | no alert | 18:08:22 | +1522 s |

## Alert volume over the whole run (input byte rate, all interfaces)

| Rule | Samples flagged | Interfaces flagged |
|---|---:|---:|
| abs(z) >= 4 | 128 | 53 of 68 |
| rate < 10% of EWMA | 342 | 50 of 68 |

Labels cover 2 interfaces per event (both ends of one link), so any flag elsewhere is unlabelled: a real side effect, normal variability, or noise. This run does not tell them apart.
