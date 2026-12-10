# Ingest consumer crashing

**Severity:** medium while at least one ingest replica is healthy, high if all are down.

## How you notice

- `kubectl -n infraguard get pods -l app.kubernetes.io/name=ingest` shows restarts or
  `CrashLoopBackOff`.
- Consumer lag grows (see [consumer-lag.md](consumer-lag.md)).
- Liveness fails: the ingest heartbeat file stopped being updated.

## What happens on its own

- A crashed consumer leaves the group; Kafka moves its partitions to the other replica after
  the session timeout, and the restarted pod rejoins.
- Batches that were stored but not yet committed are read again and skipped by the
  `event_id` check, so a crash at any point never stores an event twice.

In the consumer-kill experiment two ingest processes were killed ten times at random moments;
every event was stored exactly once (see [m10-chaos.md](../results/m10-chaos.md)).

## Check

```sh
kubectl -n infraguard logs deploy/ingest --previous | tail -50
kubectl -n infraguard describe pod <ingest-pod> | grep -A5 "Last State"
```

| Exit reason | Likely cause | Fix |
|---|---|---|
| `OOMKilled` | batch too large for the limit | lower `INFRAGUARD_INGEST_BATCH_SIZE` or raise the memory limit |
| Liveness probe failed | stuck on a slow database | see [database-unavailable.md](database-unavailable.md) |
| `SASL authentication failed` | wrong Kafka password | see [auth-failures.md](auth-failures.md) |
| Python traceback on one message | a bug the validator does not catch | fix the code; the message stays in Kafka until then |

Invalid messages (bad JSON, schema errors) do **not** crash ingest: they go to
`fleet.events.invalid` with a reason header and are counted as
`infraguard_ingest_messages_total{outcome="invalid"}`.

## Fix

Fix the cause from the table, then `kubectl -n infraguard rollout restart deploy/ingest`.

## Confirm

- Restart count stops increasing, both replicas `Ready`.
- `kgroups --describe --group infraguard-ingest` (see [shared commands](README.md#shared-commands))
  shows every partition assigned and lag falling.
