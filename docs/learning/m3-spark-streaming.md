# M3 learning note: stateful stream processing with Spark

## What M3 adds
- **Feature logic** in plain Python (`infraguard.features.series`). For each series (device,
  component, metric) it turns counters into rates, flags counter resets, gaps and first samples,
  and keeps an exponentially weighted mean and variance to give every value a z-score.
- A **Spark Structured Streaming job** (`infraguard.streaming.features_job`) with three queries
  reading the same Kafka topic:
  - `features`: per-series state with `applyInPandasWithState`, written to the `features`
    hypertable with idempotent upserts.
  - `rollups`: 1-minute windows (min, max, avg, sample count), written to `metrics_1m` once the
    watermark closes each window.
  - `raw-parquet`: an archive of raw events, partitioned by `source` and `event_date`.
- **Migration 0002** for both tables, a Docker image and a compose service (`make up-streaming`).
- **Integration tests** against real Kafka and TimescaleDB: restart from checkpoints, late data,
  and no duplicates after re-runs.
- A **benchmark on the Cisco data** (`make bench-spark`) with results in
  [`docs/results/m3-spark-features-cisco.md`](../results/m3-spark-features-cisco.md).
- Decisions: [ADR-006](../adr/006-spark-for-stateful-features.md) (why Spark),
  [ADR-007](../adr/007-event-time-watermarks-and-counters.md) (event time and late data),
  [ADR-008](../adr/008-parquet-raw-archive.md) (Parquet archive).

## Concepts to be able to explain
- **Event time vs processing time.** Event time is when the router measured the value;
  processing time is when we saw it. Rates must use event time, or a delayed batch looks like
  a traffic spike. Analogy: postmarks on letters vs the day you open your mailbox.
- **Watermark.** Spark's running answer to "how late can data still arrive?": the latest event
  time seen minus 2 minutes. Older rows are dropped, and windows older than the watermark are
  final and can be written once. A longer watermark accepts more lateness but holds more state
  and delays results.
- **Why the replay order mattered.** The Cisco CSV is grouped by sensor path: every FIB row for
  the hour, then every data-rate row, and so on. Each path is in time order, but the file as a
  whole jumps back an hour at each new path. Spark saw the clock reach 18:09 early, so it
  treated 55% of the rows as hopelessly late. A real router stream is interleaved in time, so
  the replay now does a k-way merge (`heapq.merge`) of one cursor per path. Earlier analysis
  checked order *per series* and found none out of order; order of the *stream* is a different
  property.
- **Stateful processing and checkpoints.** The previous counter value and the EWMA must survive
  a restart. Spark stores them in a state store and saves it, with the Kafka offsets, in the
  checkpoint directory. Restarting from the same checkpoint resumes exactly where it stopped;
  the test `test_restart_resumes_state_without_duplicates` proves only the very first sample of
  each counter lacks a rate.
- **Exactly-once results from at-least-once writes.** `foreachBatch` can re-run a micro-batch
  after a crash. Features use a deterministic `feature_id` and `ON CONFLICT DO NOTHING`; rollups
  use the window as the primary key and `ON CONFLICT DO UPDATE`. Re-running writes the same rows.
- **Counter resets.** A counter that goes down means a reboot or a clear, not negative traffic.
  We emit no rate and a `counter_reset` flag instead of guessing.
- **EWMA and z-score.** The EWMA is a running average that forgets old values (alpha 0.2: each
  new value has 20% weight). The z-score asks "how many typical deviations away from that
  average is this value?". It is unit-free, so one threshold can apply to many metrics.
- **Why a z-score missed 4 of 5 outages.** On the real data, `z < -4` caught only the first
  labelled port outage. When a link drops, the sample that straddles the moment is half normal,
  half zero; that first drop inflates the variance, so the next sample (zero) no longer looks
  unusual. A plain level rule, "rate below 10% of the average", caught all four events on that
  link, but flagged 1,669 samples across 53 interfaces in the hour. Neither is a detector yet;
  that comparison is M5's job, with labels and tolerance windows.

## Try it
```bash
make install
make up-streaming            # stack plus the Spark job (about 2 GB more RAM)
make replay-cisco            # now replays in event-time order
make bench-spark             # regenerate the M3 results (about 4 minutes)
uv run pytest -m spark       # Spark integration tests (Java 17+ and Docker)
```

## Interview questions
1. Your streaming job drops half its input as late, but every series is in order. How?
2. What does a watermark trade off, and how would you choose its length?
3. Why can `foreachBatch` write the same batch twice, and how do you make that harmless?
4. A byte counter goes from 9,000,000 to 1,200. What rate do you report, and why?
5. Why compute features in plain Python and call it from Spark, instead of writing Spark code?
6. Your z-score detector misses outages a simple threshold catches. What is going on, and how
   would you evaluate which detector is better without fooling yourself?
7. When would you pick Flink over Spark Structured Streaming?
