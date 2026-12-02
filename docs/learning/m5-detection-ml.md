# M5 learning note: detection baselines, an ML model, and how to judge them

## What M5 adds
- **Interface features on a common clock** (`infraguard.ml.frames`): one row per interface per
  10 s with port state, counter-derived byte rates, EWMA z-scores, rate-to-average ratios and
  error rates. It reuses the stream job's per-series code, so offline and online agree.
- **Four detectors** (`infraguard.ml.detectors`): the up-to-down state rule (M4), the z-score
  and level rules (M3), and an **Isolation Forest** (scikit-learn).
- **Event-level evaluation** (`infraguard.ml.evaluate`) with a time split and tolerance windows,
  fixed in [ADR-011](../adr/011-detection-baseline-and-evaluation.md) before any score was seen.
- **MLflow tracking and a model registry**: `make train` logs one run per detector and
  registers the forest as `infraguard-iforest` with alias `champion` (local store `mlflow.db`).
- **Spark batch scoring with a rule fallback** (`python -m infraguard.ml.score`, `make score`),
  writing `anomaly_scores` ([ADR-012](../adr/012-batch-scoring-in-spark-with-rule-fallback.md)).
- Results: [detectors](../results/m5-detection-cisco.md) and
  [Spark scoring](../results/m5-spark-scoring-cisco.md).

## Concepts to be able to explain
- **Baseline first.** A model is only interesting if it beats something simple. Like a new
  medical test: you compare it with the current one on the same patients, not on its own.
- **Leakage.** If the model sees anything from the period it is tested on (rows, labels, or a
  threshold picked by looking at results), its score is too good to be true. Here the forest
  trains only on data before the first event, and its alarm threshold is the 99.9th
  percentile of its own training scores, with no labels involved.
- **Splitting by time, not at random.** Telemetry rows next to each other are almost the same.
  A random split puts near-copies in train and test, which is a quiet form of leakage.
- **Event-level metrics.** An outage that lights up 30 rows is still one outage. We merge
  alerts into episodes and ask: was each event caught (recall), how late (delay), and how many
  episodes were noise (precision, false episodes per device-day)?
- **Tolerance windows.** Labels here are written to the minute, so "on time" has to allow for
  that. The window (90 s) is part of the protocol; widening it after seeing results would be
  cheating.
- **Unsupervised anomaly detection.** An Isolation Forest builds random trees that split the
  data; points that get isolated in few splits are unusual. It needs no labels, but it finds
  *unusual*, not *bad*. Those are different things, as the results show.
- **Model registry and aliases.** A registry stores versions of a model; an alias such as
  `champion` names the one production should use. The scorer asks for the alias, so promoting
  a new version needs no code change, and rolling back is moving the alias.
- **Fallbacks.** If the model cannot be loaded, the scorer uses the state rule and says so on
  every row. A missing model must never silently mean "nothing is wrong".

## What we measured (2026-12-02, one lab hour, 6 labelled events)
- The **state rule** found **6 of 6** events (both ends of each link count) with **0** false
  episodes. With the peer port added to the labels, pf-6 is visible through leaf3, even though
  the labelled switch sends no telemetry.
- The **level rule** also found 6 of 6 but raised **1,436** episodes on 258 interfaces; the
  **z-score** found 1 of 6 with 169 episodes.
- The **Isolation Forest** found **2 of 6** and raised **95** episodes, **93** of them on
  management ports, whose bursty traffic is unusual but harmless. It flagged **none** of the 10
  rows where a port went down: 39% of training rows already show a down port (unused ports are
  always down), so "down" is not unusual to it.
- **Spark batch scoring** matched the offline trainer on all **230,353** interface-steps and
  scored the hour's 1.9 million interface events in **26 s** on 4 vCPUs.
- So the default detector stays the state rule; the forest is registered and scored, but it
  is not trusted to alert. That is a result, not a failure: it says what the next model needs
  (features that separate a *change* from a *state*, and scoping to data-plane ports).

## Try it
```bash
make data && make train      # writes docs/results/m5-detection-cisco.md, fills mlflow.db
uv run python benchmarks/score_cisco_spark.py              # Spark scoring vs offline check
```

## Questions to test yourself
1. Why would a random 80/20 split of rows give the forest a better score than it deserves?
2. The level rule caught every event. Why is it still a bad alerting rule?
3. What two changes to the features would most likely help the forest here, and why?
4. What does the scorer write when the registry is down, and why is that better than failing?
