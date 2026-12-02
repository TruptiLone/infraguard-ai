# ADR-009: Rule-based device health states with hysteresis; silence is "unknown"

- Status: accepted
- Date: 2026-12-02
- Milestone: M4

## Context
Operators need one answer per device: is it fine, is it struggling, is it broken, or do we
not know? That answer drives the NOC dashboard, alerts, and later the incident correlation
(M7) and agent workflows (M11). It must be explainable ("why is leaf3 red?"), stable (no
flapping on every evaluation), and honest when data is missing.

## Options considered
1. **Rules over recent signals plus a small state machine.** Heartbeat, interface
   transitions, error-counter rates, reboots. Each state carries its reasons.
2. **An anomaly score from a model** (M5) mapped to states by thresholds.
3. **Alertmanager alerts only**, with no stored per-device state.

## Decision
Option 1, in its own service (`infraguard.health`) that reads raw metrics from TimescaleDB
every 10 s, so it works even when the Spark job is down.

- States: `unknown`, `healthy`, `degraded`, `fault_detected`.
- `unknown` when there is no telemetry within the heartbeat timeout (60 s). A silent device
  is never shown as healthy.
- `fault_detected` when an interface that was up within the last 15 minutes is down now.
- `degraded` when an interface's CRC or input error counter rises by at least 1 error/s over
  the 2-minute window, or the device reports a new `boot_id`.
- Worse states are entered at once. Returning to `healthy` needs 3 clean evaluations in a
  row (hysteresis).
- Every transition is stored with its reasons in `device_health_transitions`.
- For dataset replays, a `data` clock judges freshness against the newest event instead of
  the wall clock.

## Consequences
- Thresholds (60 s, 15 min, 1 error/s, 3 evaluations) are lab starting points, not tuned
  values. M5 evaluates detection quality against labels.
- An interface shut down on purpose looks like a fault for up to 15 minutes. Telling intent
  from failure needs config data (M8).
- A port that is down for longer than the lookback stops counting as a fault.
- Option 2 can later feed the same state machine as one more signal.

## How we would know this was wrong
Operators ignore the states because they flap or miss real faults; measured on the Cisco
labels (`docs/results/m4-health-cisco.md`) and later in M5.
