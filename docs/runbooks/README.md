# Runbooks

One page per failure mode. Each page says how you notice it, what the system already does on
its own, what to check, how to fix it, and how to confirm it is fixed. The automatic behaviour
described here is tested by `benchmarks/chaos.py` (results in
[docs/results/m10-chaos.md](../results/m10-chaos.md)).

| Symptom | Runbook |
|---|---|
| Ingest logs `Broker transport failure`, producers time out | [Kafka broker down](kafka-broker-down.md) |
| Ingest restarting, `/health/ready` returns 503, `connection refused` to Postgres | [Database unavailable](database-unavailable.md) |
| Ingest pods in `CrashLoopBackOff` or restarting | [Ingest consumer crashing](ingest-consumer-crash.md) |
| Spark feature job restarted or features stopped updating | [Spark job restarted](spark-job-restart.md) |
| `infraguard_ingest_consumer_lag_messages` keeps growing | [Consumer lag](consumer-lag.md) |
| API returns 401/403, or a service logs `SASL authentication failed` | [Authentication failures](auth-failures.md) |

## The guarantees these runbooks rely on

- **At-least-once delivery, idempotent writes (ADR-003).** Ingest commits Kafka offsets only
  after the database insert succeeds; the insert ignores an `event_id` it already has. So a
  crash or restart re-reads a batch but never stores it twice. Restarting a service is always
  safe.
- **Producers retry.** The producer is idempotent (`enable.idempotence=true`) and waits for
  acknowledgement; events produced while the broker is down are buffered and sent when it
  returns.
- **Spark resumes from its checkpoint (ADR-006).** Feature inserts skip rows that already exist
  and one-minute rollups are upserted, so a replayed micro-batch writes the same rows again.

## Shared commands

Kubernetes (namespace `infraguard`, kind overlay):

```sh
kubectl -n infraguard get pods
kubectl -n infraguard logs deploy/ingest --since=10m
kubectl -n infraguard describe pod <pod>
kubectl -n infraguard rollout restart deploy/<name>
```

Docker Compose (local stack): `docker compose ps`, `docker compose logs --since 10m ingest`,
`docker compose restart ingest`.

Kafka admin commands run inside the broker pod against its loopback-only `INTERNAL` listener
(`127.0.0.1:9094`, plaintext, reachable only from inside that container), so no password is
needed:

```sh
kubectl -n infraguard exec -it kafka-0 -- sh
alias kgroups='/opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server 127.0.0.1:9094'
kgroups --describe --group infraguard-ingest
```
