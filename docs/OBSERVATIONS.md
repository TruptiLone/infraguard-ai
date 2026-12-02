# Observations log

What building and measuring InfraGuard taught us, newest first. Each entry is something we
measured or verified, with the evidence and the decision it led to. Nothing here is a
target or an estimate.

| Date | Milestone | Observation | Evidence | Why it matters / decision |
|---|---|---|---|---|
| 2026-12-02 | M2 | The router's built-in traffic rate (`data-rate`) is a smoothed average and reacts slowly to an outage. | After spine2 Hu0/0/0/8 went down, the reported input rate took **71 s** to fall below 10% of normal; the rate computed from two consecutive `bytes-received` samples fell below 10% after **10 s**. [EDA report](results/m2-cisco-portflap-eda.md#observations-that-shape-later-milestones) | Detection features in M3 use rates derived from counters, not the device's own rate field. |
| 2026-12-02 | M2 | The `carrier-transitions` ("link flap") counter never changes in this dataset. | **0 of 638** interfaces show any change, including ports that were pulled or shut down during labelled events. [EDA report](results/m2-cisco-portflap-eda.md#observations-that-shape-later-milestones) | Link flaps are detected from interface state (`interface_oper_up`) and BGP session counts. Lesson: verify a field against labelled events before trusting its name. |
| 2026-12-02 | M2 | Port events show up in interface state within seconds of the labelled time, and spine-leaf link events also drop BGP sessions. | First "port down" sample within **+1 s to -58 s** of the labelled minute for 5 events; for the 4 events on the spine2-leaf3 link, established BGP sessions fell from 64 to 62 on spine2 and from 36 to 34 on leaf3 (no change for the leaf3-rswA5 fiber pull). [EDA report](results/m2-cisco-portflap-eda.md#labelled-events-as-seen-in-telemetry) | Labels are minute-rounded local time, so M5 evaluation uses tolerance windows. These are operator actions with no precursor, so results are reported as detection delay, not prediction lead time. |
| 2026-12-02 | M2 | The dataset's timing is clean. | Median sample interval **5.52 s** (p99 8.49 s); **0** gaps over 15 s, **0** out-of-order samples, **0** counter resets across 13,542 series. [EDA report](results/m2-cisco-portflap-eda.md#sampling-and-data-quality) | Late-data and counter-reset handling in M3 must be tested with the simulator's fault scenarios, because this data never exercises them. |
| 2026-12-02 | M2 | CRC errors are rare in this lab. | Only **1** interface shows any change in `crc-errors` during the run. [EDA report](results/m2-cisco-portflap-eda.md#observations-that-shape-later-milestones) | CRC-based degradation detection needs simulator scenarios or another dataset for training and evaluation. |
| 2026-12-02 | M1 | A crash between the database commit and the Kafka offset commit causes no duplicates. | Integration test `test_crash_after_db_commit_before_offset_commit_is_safe`: the re-delivered batch inserts **0** new rows; full replay of the same events leaves the row count unchanged. | Confirms ADR-003: at-least-once delivery plus deterministic IDs and a unique index, instead of relying on exactly-once. |

## How to add an entry
At the end of every milestone, add rows at the top of the table for anything measured that
changed a decision or surprised us. Link the evidence (results doc, test, benchmark) and give
the numbers.
