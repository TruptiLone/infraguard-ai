# ADR-007: Event time, a 2-minute watermark, and explicit handling of late data and counter resets

- Status: accepted
- Date: 2026-12-02
- Milestone: M3

## Context
Telemetry has two clocks: when the device measured a value (event time) and when we received
it. Network paths, collector restarts and replays all delay or reorder delivery. Counters
(bytes, packets, errors) only grow, except when a device reboots or a counter is cleared.

## Decision
- **All features use event time.** Processing time is never used to compute a rate.
- **Watermark of 2 minutes** on `event_time`. Rows older than (latest event time seen - 2 min)
  are dropped by Spark and counted (`numRowsDroppedByWatermark`). 1-minute rollups are emitted
  in append mode only once their window is closed by the watermark, so a written rollup is
  final.
- **Per-series state also guards order.** A sample older than or equal to the series' last
  sample is dropped and counted (`dropped_late`), so a late duplicate can never corrupt a rate.
- **Counter resets** (value decreases, or `boot_id` changes) produce no rate and the flag
  `counter_reset`. We never emit a negative rate and never guess a wrap value.
- **Gaps** longer than 60 s produce no rate and the flag `gap`, because a rate across a long gap
  hides what happened inside it.
- **Idle state expires** after 30 minutes of event time with no samples, so state does not grow
  forever as interfaces come and go.

## Consequences
- Producers must deliver roughly in event-time order. A source that is out of order by more
  than 2 minutes loses data. This happened in M3: the Cisco CSV is grouped by sensor path, and
  replaying it in file order dropped **525,582 of 947,416** rows (55%). The replay adapter now
  merges paths into event-time order (see OBSERVATIONS).
- A longer watermark tolerates more delay but delays rollups and holds more state. 2 minutes is
  12-24 samples at this cadence.
- A corrected value for an old sample is not applied. Corrections belong in a batch backfill.

## How we would know this was wrong
`numRowsDroppedByWatermark` or `dropped_late` is non-zero in normal operation with a live
collector (not a replay), or real devices report legitimate counter wraps that we flag as
resets often enough to hide real problems.
