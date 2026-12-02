# M2 results: Cisco port-flap dataset, exploratory analysis

Produced by `analysis/eda_cisco_portflap.py` on 2026-12-02. Dataset `cisco-ie-portflap` at upstream commit `e2bd39fbafd0` (CDLA-Permissive-1.0), file SHA-256 verified.

## Volume and coverage

| Measure | Value |
|---|---:|
| CSV rows read | 1,227,576 |
| TelemetryEvents produced | 8,039,477 |
| Rows from paths not mapped (skipped, counted) | 37,037 |
| Unparseable values | 0 |
| Telemetry devices | 15 |
| Interfaces with state telemetry | 638 |
| Distinct metrics | 32 |
| Distinct series | 13,542 |
| First sample (UTC) | 2017-09-01 17:08:57 |
| Last sample (UTC) | 2017-09-01 18:09:02 |

Unmapped path: `openconfig-interfaces:interfaces/interface/subinterfaces/subinterface/state` (37,037 rows; configuration-only leaves such as MTU).

## Sampling and data quality

| Measure | Value |
|---|---:|
| Median interval between samples of one series | 5.52 s |
| p95 interval | 7.57 s |
| p99 interval | 8.49 s |
| Max interval | 9.79 s |
| Gaps longer than 15 s | 0 |
| Out-of-order samples within a series | 0 |
| Repeated timestamps within a series | 0 |
| Counter decreases (resets or wraps) | 0 |

## Labelled events as seen in telemetry

Labels come from the dataset's case file, which gives start and end to the minute in PDT (converted to UTC here). Observed times are the first telemetry sample showing the change, so the difference mixes real delay with up to 60 s of label rounding.

| Event | Device / port | Labelled start | First sample port down | Delay vs label | Port back up | Carrier transitions in window | Min BGP sessions on device (baseline) |
|---|---|---|---|---:|---|---:|---|
| pf-1 transceiver_pull | spine2 HundredGigE0/0/0/8 | 17:15 | 17:14:56 | -4 s | 17:17:35 | 0 | 62 (64) |
| pf-2 transceiver_pull | leaf3 HundredGigE0/0/0/8 | 17:21 | 17:21:01 | +1 s | 17:23:13 | 0 | 34 (36) |
| pf-3 admin_down | spine2 HundredGigE0/0/0/8 | 17:28 | 17:27:59 | -0 s | 17:30:06 | 0 | 62 (64) |
| pf-4 admin_down | leaf3 HundredGigE0/0/0/8 | 17:35 | 17:34:14 | -46 s | 17:38:43 | 0 | 34 (36) |
| pf-5 fiber_pull | leaf3 HundredGigE0/0/0/30 | 17:43 | 17:42:01 | -58 s | 17:43:46 | 0 | 36 (36) |
| pf-6 fiber_pull | rswA5 Ethernet1/30 | 17:48 | not a telemetry device | | | | |

## Observations that shape later milestones

1. **`carrier-transitions` never changes.** 0 of 638 interfaces show any change in this counter, even on ports that went down. Link flaps must be detected from interface state (`interface_oper_up`) and BGP session counts, not this counter.
2. **CRC errors are rare.** 1 interface(s) show any change in `crc-errors` during the run.
3. **`data-rate` is a smoothed average, not an instantaneous rate.** After spine2 Hu0/0/0/8 went down at 17:14:56, its reported input rate took 71 s to fall below 10% of its baseline, while the rate computed from consecutive `bytes-received` samples fell below 10% after 10 s. Detection features should use counter-derived rates (M3).
4. **Clean timing.** No gaps, reordering, duplicates or counter resets in this run, so the reset-handling and late-data logic of M3 must be tested with the simulator, not this data.
5. **Detection, not prediction.** The labelled events are operator actions; telemetry shows them as they happen, with no precursor signal. Results on this data should be reported as detection delay, not lead time.

## Adapter throughput (single process, informational)

Parsing and validating 8,039,477 events took 75.9 s (105,875 events/s) on x86_64 with 4 vCPUs, Python 3.12.3. This is CSV parsing plus Pydantic validation only, not an end-to-end pipeline benchmark.
