# M4 results: health states on the Cisco port-flap data

Produced by `benchmarks/health_cisco_backtest.py` on 2026-12-02. Machine: x86_64, 4 vCPUs; TimescaleDB in Docker on the same host. Data: 8,039,477 metric rows from 15 devices, 17:08:57 to 18:09:02 UTC on 2017-09-01.

Health was evaluated every 10 s of data time with the default rules: heartbeat timeout 60 s, window 120 s, lookback 15 min, error threshold 1/s, 3 clean evaluations to recover.

## Evaluation cost

| Measure | Value |
|---|---:|
| Evaluations | 361 |
| Median time per fleet evaluation | 329 ms |
| p99 time per fleet evaluation | 461 ms |

## Labelled events: first fault_detected transition naming the labelled port

| Event | Device / port | Labelled start (UTC) | First fault | Delay vs label |
|---|---|---|---|---:|
| pf-1 transceiver_pull | spine2 HundredGigE0/0/0/8 | 17:15 | 17:14:57 | -3 s |
| pf-2 transceiver_pull | leaf3 HundredGigE0/0/0/8 | 17:21 | 17:21:07 | +7 s |
| pf-3 admin_down | spine2 HundredGigE0/0/0/8 | 17:28 | 17:28:07 | +7 s |
| pf-4 admin_down | leaf3 HundredGigE0/0/0/8 | 17:35 | 17:34:17 | -43 s |
| pf-5 fiber_pull | leaf3 HundredGigE0/0/0/30 | 17:43 | 17:46:07 | +187 s |
| pf-6 fiber_pull | rswA5 Ethernet1/30 | 17:48 | none | not detected |

## All transitions after the first evaluation

| Device | To state | Count |
|---|---|---:|
| leaf3 | fault_detected | 6 |
| leaf3 | healthy | 6 |
| spine2 | fault_detected | 4 |
| spine2 | healthy | 4 |

<details><summary>Every transition</summary>

| Time (UTC) | Device | From | To | Reasons |
|---|---|---|---|---|
| 17:14:57 | spine2 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:15:07 | leaf3 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:17:57 | spine2 | fault_detected | healthy |  |
| 17:18:07 | leaf3 | fault_detected | healthy |  |
| 17:21:07 | leaf3 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:21:07 | spine2 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:23:37 | leaf3 | fault_detected | healthy |  |
| 17:23:37 | spine2 | fault_detected | healthy |  |
| 17:28:07 | leaf3 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:28:07 | spine2 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:30:17 | leaf3 | fault_detected | healthy |  |
| 17:30:17 | spine2 | fault_detected | healthy |  |
| 17:34:17 | leaf3 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:34:17 | spine2 | healthy | fault_detected | HundredGigE0/0/0/8 went down |
| 17:38:57 | leaf3 | fault_detected | healthy |  |
| 17:38:57 | spine2 | fault_detected | healthy |  |
| 17:46:07 | leaf3 | healthy | fault_detected | HundredGigE0/0/0/30 went down |
| 17:48:47 | leaf3 | fault_detected | healthy |  |
| 17:51:27 | leaf3 | healthy | fault_detected | HundredGigE0/0/0/30 went down |
| 17:58:57 | leaf3 | fault_detected | healthy |  |

</details>
