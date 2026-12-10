# Consumer lag growing

**Severity:** medium. Data is safe in Kafka but dashboards and alerts fall behind real time.

## How you notice

- `infraguard_ingest_consumer_lag_messages` (summed over instances) rises and keeps rising.
- `infraguard_health_data_age_max_seconds` grows; devices may turn `unknown` (stale data).

A short rise after a restart or a broker outage is expected and drains on its own. It is a
problem when it grows for several minutes under normal load.

## Check

```sh
kgroups --describe --group infraguard-ingest     # lag per partition, which consumer owns it
kubectl -n infraguard top pods -l app.kubernetes.io/name=ingest
```

| What you see | Likely cause |
|---|---|
| Lag on every partition, ingest CPU high | ingest is at capacity |
| Lag on every partition, ingest CPU low | waiting on the database (slow inserts, locks) |
| Lag on some partitions, no owner | a consumer is stuck or crashing ([ingest-consumer-crash.md](ingest-consumer-crash.md)) |
| Producer rate much higher than usual | a burst or a misbehaving device |

## Fix

- **At capacity:** add ingest replicas (`kubectl -n infraguard scale deploy/ingest --replicas=N`).
  More replicas than partitions (6) do not help; add partitions first.
- **Slow database:** check `pg_stat_activity` for long-running queries and disk I/O; see the
  measured insert rate in [m10-load-test.md](../results/m10-load-test.md).
- **Burst:** it drains on its own once the burst ends; confirm the producer rate is normal.

## Confirm

Lag returns to its normal level (a few hundred messages at the measured load) and
`infraguard_health_data_age_max_seconds` falls back.
