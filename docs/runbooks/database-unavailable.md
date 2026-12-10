# Database unavailable (TimescaleDB)

**Severity:** high. Nothing new is stored and the API cannot answer queries; Kafka keeps every
event until the database returns.

## How you notice

- `/health/ready` on ingest and the API returns 503 (readiness checks the schema version).
- Ingest logs `connection refused` / `the database system is starting up`, and ingest restarts.
- API requests return 503 or 500.

## What happens on its own

- Ingest fails the insert, does **not** commit the offset, exits, and is restarted (by
  Kubernetes or Compose). Until the database returns, it keeps restarting; each restart is
  harmless because nothing was committed.
- Once the database is back, ingest re-reads the uncommitted batches; inserts skip any
  `event_id` already stored, so nothing is duplicated.

In the database-outage experiment the ingest process restarted repeatedly during the outage and
then stored every event exactly once (see [m10-chaos.md](../results/m10-chaos.md)).

## Check

```sh
kubectl -n infraguard get pod timescaledb-0
kubectl -n infraguard logs timescaledb-0 --previous
kubectl -n infraguard exec timescaledb-0 -- pg_isready -U infraguard
kubectl -n infraguard exec timescaledb-0 -- df -h /var/lib/postgresql/data
```

## Fix

1. Disk full: grow the PVC (2 Gi by default in the kind overlay), or agree on a shorter
   retention and apply it with TimescaleDB's `add_retention_policy`.
2. Crash on startup after an upgrade: check the TimescaleDB extension version matches the image.
3. Too many connections: check `SELECT count(*) FROM pg_stat_activity;` and the pool sizes.
4. Otherwise delete the pod and let the StatefulSet recreate it.

Never delete the PVC. If the migration job failed, rerun it:
`kubectl -n infraguard delete job migrate && kubectl apply -k deploy/k8s/overlays/kind`
(the migration is idempotent).

## Confirm

- `pg_isready` reports `accepting connections`.
- `/health/ready` returns 200 on ingest and the API.
- Ingest restart count stops growing and consumer lag drains.
