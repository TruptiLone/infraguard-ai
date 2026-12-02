# ADR-012: Batch scoring in Spark with a rule fallback, not a model-serving service

- Status: accepted
- Date: 2026-12-02
- Milestone: M5

## Context
The registered Isolation Forest has to score fleet telemetry somewhere. Scores feed
dashboards and, later, incident correlation (M7). Nothing downstream needs a per-request
answer in milliseconds; it needs every interface scored every 10 s step, reproducibly.

## Options considered
1. **A model-serving service** (MLflow serve, FastAPI wrapper) called per feature row. One more
   service to run, scale and secure, and a network hop per row for no latency benefit.
2. **Score inside the streaming job.** Couples a model reload to the job that owns Kafka
   offsets and state; a bad model could stall ingestion of features.
3. **A Spark batch job** over the Parquet archive (ADR-008) that builds features per interface
   with `applyInPandas`, scores them, and upserts into `anomaly_scores`.

## Decision
Option 3 (`python -m infraguard.ml.score`). The driver resolves
`models:/infraguard-iforest@champion` once, checks that the model's recorded feature list
matches the code, and ships the downloaded model directory to executors by path.

If the model cannot be resolved, loaded or run, the job scores with the up-to-down state rule
and records `detector = 'state_rule'` on each row. Rows are keyed on (device, interface,
detector, step), so re-scoring a period overwrites instead of duplicating.

## Consequences
- Scores lag by the batch interval. M7 will schedule the job (Temporal, ADR-017); for now it is
  run by hand or by `make score`.
- The same `interface_frame` function builds features for training and scoring, so
  training/serving skew is limited to data that arrives late.
- The fallback hides nothing: dashboards can show which detector produced each row.

## How we would know this was wrong
A requirement for sub-second scores (for example, an automated action in M11 that cannot wait
for a batch), or batch runs that take longer than their interval.
