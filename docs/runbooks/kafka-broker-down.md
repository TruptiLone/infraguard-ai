# Kafka broker down

**Severity:** high. New telemetry is not stored while the broker is down; nothing is lost if it
returns before producer buffers fill.

## How you notice

- `infraguard_ingest_rows_inserted_total` stops increasing on every ingest instance.
- Ingest and producer logs show `Broker transport failure` / `Connection refused` to `kafka:9092`.
- `kubectl -n infraguard get pods` shows `kafka-0` not `Running`/`Ready`, or restarting.

## What happens on its own

- Producers keep events in memory and retry; they are delivered once the broker is back.
- Ingest consumers keep retrying the connection; they do not crash and do not commit offsets.
- When the broker returns, ingest resumes from the last committed offset and drains the backlog.

In the broker-kill experiment every acknowledged event was stored exactly once and the backlog
drained within seconds of the broker returning (see
[m10-chaos.md](../results/m10-chaos.md)).

## Check

```sh
kubectl -n infraguard get pod kafka-0 -o wide
kubectl -n infraguard describe pod kafka-0        # OOMKilled? Evicted? volume problems?
kubectl -n infraguard logs kafka-0 --previous     # why the last container exited
kubectl -n infraguard get pvc                     # the data volume is Bound
```

## Fix

1. If the pod is crash-looping on startup, read `--previous` logs first. Common causes: the
   data volume is full (`No space left on device`; grow the PVC) or the TLS certificate secret
   is missing (`kafka-tls`; recreate it with `deploy/k8s/overlays/kind/make-secrets.sh`).
2. If it was OOM-killed, raise the memory limit in `deploy/k8s/base/kafka.yaml`.
3. Otherwise delete the pod and let the StatefulSet recreate it:
   `kubectl -n infraguard delete pod kafka-0`.

Do **not** delete the PVC: it holds the unconsumed messages.

## Confirm

- `kafka-0` is `Ready`.
- `infraguard_ingest_rows_inserted_total` is increasing again.
- Consumer lag returns to its normal level (see [consumer-lag.md](consumer-lag.md)).
