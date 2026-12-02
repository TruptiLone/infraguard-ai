# M4 learning note: device health and observability

## What M4 adds
- A **health service** (`infraguard.health`) that judges every device every 10 s and stores
  its state, the reasons, and every transition. Rules and state machine are plain Python
  (`health/state.py`) with unit tests; the service reads raw metrics from TimescaleDB.
- **API endpoints**: `GET /api/v1/health` (counts and every device needing attention, worst
  first), `GET /api/v1/devices/{id}/health` (state, reasons, transition history), and a
  `health` field on the device list.
- **Prometheus metrics** from the ingest worker, the health worker and the API, plus alert
  rules checked by `promtool` in CI.
- **Grafana** with two dashboards generated from code: a NOC view (fleet health) and a platform
  view (is the pipeline keeping up?). `make up`, then open http://localhost:3000.
- A **backtest** of the health rules over the Cisco data against the labelled port events:
  [`docs/results/m4-health-cisco.md`](../results/m4-health-cisco.md).
- Decisions: [ADR-009](../adr/009-device-health-state-machine.md) (health states) and
  [ADR-010](../adr/010-prometheus-grafana-observability.md) (metrics and dashboards).

## Concepts to be able to explain
- **Heartbeats and "unknown".** A device that stops talking is not healthy; we simply do not
  know. Like a patient monitor that loses its signal: the screen shows "no signal", not a
  normal heartbeat. After 60 s without telemetry a device becomes `unknown`.
- **State machines.** A device is in exactly one state; rules decide the next one. Storing
  `since` and every transition answers "how long has it been red, and why?".
- **Hysteresis.** A thermostat does not switch the heating on and off at exactly 20.0 °C, or
  it would click all day. Likewise, a device goes red at once but must look clean for 3
  evaluations in a row before it goes green, so a flapping link does not flap the dashboard.
- **Prometheus's pull model.** Each service exposes current numbers on `/metrics`; Prometheus
  scrapes them every 10 s and stores the time series. Services stay simple and a dead
  service shows up as `up == 0`.
- **Metric types.** A *counter* only goes up (messages processed); you look at its `rate()`.
  A *gauge* goes up and down (consumer lag, devices per state). A *histogram* counts
  observations in buckets (batch latency) so you can compute percentiles with
  `histogram_quantile()` across many instances.
- **Cardinality.** Every distinct label combination is a separate time series. A `device_id`
  label on 10,000 devices times 20 metrics is 200,000 series, which is how Prometheus servers
  run out of memory. Per-device detail lives in the database; metrics carry route templates
  and states, not ids.
- **Consumer lag.** The distance between the newest message in a Kafka partition and the
  consumer's position. Flat lag means the consumer keeps up; growing lag means it does not,
  whatever the throughput graph says.
- **Freshness vs latency.** Batch latency is how long our code takes; freshness (commit time
  minus device event time) is what the operator experiences. Replays of old data show a huge
  freshness value on purpose.
- **Alert on symptoms, with `for:`.** Alert when users would notice (data stale, lag growing
  for 5 minutes), not on every blip; `for:` requires the condition to hold before firing.
- **Dashboards as code.** Dashboards built by hand in a UI drift and cannot be reviewed. Here a
  Python script generates the JSON, Grafana loads it read-only, and a test fails if the
  committed JSON is stale.

## Try it
```bash
make up                      # stack incl. health, Prometheus (:9090), Grafana (:3000)
make demo                    # fleet health and device data through the API
# The simulator injects a CRC burst on leaf-02 (~3 min), silences leaf-04 (~6 min)
# and reboots host-01 (~7 min). Watch the NOC dashboard change.
make check-monitoring        # promtool validation of the Prometheus config and alerts
make dashboards              # regenerate dashboard JSON after editing the generator
```

## Interview questions
1. Why is a device with no recent telemetry "unknown" rather than "healthy" or "down"?
2. What is hysteresis, and what goes wrong without it?
3. Why must `device_id` never be a Prometheus label in a large fleet? Where does per-device
   data go instead?
4. Throughput looks fine but the data on the dashboard is 10 minutes old. Which metric tells
   you why?
5. Counter, gauge, histogram: which would you use for batch latency, and why can't you average
   p99s from several instances?
6. An operator shuts a port on purpose and the device turns red. How would you fix that, and
   what data do you need?
