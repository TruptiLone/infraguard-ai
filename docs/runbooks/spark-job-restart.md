# Spark feature job restarted

**Severity:** low. Raw telemetry and alerts keep flowing; only the rolling features
(`features`, `metrics_1m`) pause.

## How you notice

- The newest feature stops advancing: `SELECT max(event_time) FROM features;`
- The Spark container restarted (`docker compose ps spark-features`).

## What happens on its own

Spark Structured Streaming keeps its Kafka offsets and window state in the checkpoint directory
(`INFRAGUARD_CHECKPOINT_DIR`). After a restart it replays the micro-batch it was in the middle of
and continues. Feature inserts skip a `(feature_id, event_time)` that already exists and
one-minute rollups are upserted by `(device_id, component_id, metric_name, bucket)`, so a
replayed batch leaves the same rows.

In the Spark-kill experiment the job was killed mid-run and restarted; its final feature rows
were identical to an uninterrupted run (see [m10-chaos.md](../results/m10-chaos.md)).

## Check

```sh
docker compose logs --since 15m spark-features | grep -iE "error|exception|checkpoint"
docker compose exec spark-features ls /data/checkpoints
```

## Fix

1. `OutOfMemoryError`: raise the container memory limit (2 GB by default) or lower
   `SPARK_MASTER` parallelism.
2. `Cannot read checkpoint` / offsets no longer exist in Kafka (retention passed while the job
   was down): the checkpoint cannot be used. Move it aside and restart; the job starts from the
   earliest offsets still in Kafka. Features for the gap can be rebuilt from the raw Parquet
   archive (ADR-008).
3. Otherwise `docker compose restart spark-features`.

Never delete the checkpoint as a first step: that loses the window state and the offsets.

## Confirm

`max(event_time)` in `features` advances again within a few trigger intervals.
