# ADR-010: Prometheus metrics with low-cardinality labels; Grafana dashboards generated as code

- Status: accepted
- Date: 2026-12-02
- Milestone: M4

## Context
We need to see whether the pipeline keeps up (throughput, consumer lag, batch latency,
invalid-event rate, data freshness) and whether devices are healthy. The same signals
should drive alerts.

## Decision
- Every long-running service exposes Prometheus metrics: the ingest and health workers on
  port 9108, the API on `/metrics`.
- **Labels stay low-cardinality.** No `device_id`, interface or raw URL path as a label; the
  API labels by route template. Per-device detail lives in TimescaleDB and is shown in
  Grafana through the PostgreSQL datasource. A fleet of 10,000 devices must not create
  10,000 time series per metric.
- Consumer lag is measured by the consumer itself (log end offset minus position, sampled at
  most every 5 s), so it needs no extra exporter.
- Alert rules live in `monitoring/prometheus/alerts.yml` and are checked by `promtool` in CI.
- Dashboards are generated from Python (`monitoring/grafana/build_dashboards.py`); a unit
  test fails if the committed JSON is stale. Grafana loads them read-only through
  provisioning.

## Consequences
- The Spark job is not scraped yet. Its progress is visible in the Spark UI and checkpoints;
  exporting `StreamingQueryProgress` is follow-up work.
- Grafana reads TimescaleDB with the application user in the local stack. A read-only role
  comes with the security work in M9.
- No Alertmanager yet: alerts are visible in Prometheus only.

## How we would know this was wrong
Prometheus memory grows with fleet size (a cardinality leak), or operators cannot answer
"why is this device red?" from the dashboards.
