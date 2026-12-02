# ADR-011: Rule and statistical baselines before ML; event-level evaluation with a time split

- Status: accepted
- Date: 2026-12-02
- Milestone: M5

## Context
M3 and M4 each tried one detector on the Cisco port-flap hour and got very different answers
(z-score caught 1 of 5 events; the health state rule caught all of them). Neither was scored
the same way, and neither was compared with a model. Before a model can be trusted, every
detector needs the same yardstick, and the yardstick must not leak future information.

What we have to work with is small: one hour from one lab, 15 devices, 6 labelled events,
labels rounded to the minute in local time. That rules out a supervised model: 6 positives
cannot train or fairly test a classifier such as XGBoost.

## Options considered
1. **Supervised classifier (XGBoost) on labelled rows.** Needs many labelled events; with 6,
   any score would mostly measure luck, and every train/test split would hold 1-2 events.
2. **Unsupervised Isolation Forest on interface features, trained only on data before the
   first event**, compared with rule and statistical baselines on the later data.
3. **No model yet; only rules.** Honest, but leaves the plan's ML question unanswered.

## Decision
Option 2, with a fixed protocol written before any detector was scored:

- **Unit:** one feature row per interface per 10 s (`infraguard.ml.frames`), built with the
  same per-series code as the Spark stream job, so offline and online features agree.
- **Split by time:** train on data before 17:13:30 UTC (90 s before the first label), test on
  everything after. Features only look backwards, so computing them before splitting leaks
  nothing. The trainer refuses to run if a label window overlaps training.
- **Threshold without labels:** the forest alerts above the 99.9th percentile of its own
  training scores.
- **Baselines:** the up-to-down state rule (M4), the EWMA z-score below -4 (M3) and the 10%
  level rule (M3), all scored on the same test rows.
- **Event-level metrics:** alerting rows on one interface less than 60 s apart form one
  episode. An episode matches an event if it is on either end of the affected link and starts
  within 90 s of the labelled start-to-end window. We report events detected, episode
  precision, false episodes per device-day and detection delay.
- Each detector is one MLflow run under one parent run; the forest is registered as
  `infraguard-iforest` with alias `champion`.

## Consequences
- The labels file gained `remote_component_id`, so both ends of a link count. This is what
  makes pf-6 (whose labelled device sends no telemetry) observable through leaf3.
- Results are for one lab hour. They pick a default; they do not prove a fleet false-alarm
  rate. A device-day here is 15 devices x ~56 minutes, so one false episode is a large rate.
- Tolerance (90 s) and merge gap (60 s) are part of the protocol; changing them needs a new
  ADR, because tuning them after seeing results would flatter whichever detector we like.

## How we would know this was wrong
A second labelled dataset (simulator scenarios at scale, or a longer real capture) where the
ranking of detectors changes, or where a supervised model has enough events to beat the
forest on held-out episodes.
