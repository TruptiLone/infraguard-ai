# ADR-013: Optical failure dataset used locally only; detection delay and lead time kept apart

- Status: accepted
- Date: 2026-12-02
- Milestone: M6

## Context
M6 studies optical degradation on the only public optical failure telemetry we found with
labels: the ARNO testbed datasets (Network-And-Services/optical-failure-dataset). Two problems:

1. **Licensing.** The upstream repository has no license file. Without one, the default is
   "all rights reserved", so we may not redistribute the data, even though the authors publish
   it openly for research and cite it in papers.
2. **Honest claims.** It is tempting to report "the model predicted the failure N seconds
   early". The failures here are attenuation steps injected on a schedule; nothing in the
   physics can warn of a scheduled step, so any apparent lead time is a measurement artifact
   (clock offsets, a previous failure's tail, chance dips).

## Options considered
1. Commit a copy or a sample of the data for tests. Not allowed without a license.
2. Skip the dataset and use only the simulator. Loses the only real optical labels.
3. Download it at analysis time with pinned checksums, never commit it, publish only derived
   statistics with attribution, and measure delay and lead time separately.

## Decision
Option 3.

- `data/manifests/optical-failure.json` pins the upstream commit, URLs and SHA-256 of both
  files, says `"license": "none stated"`, and carries a usage note. `make data-optical`
  downloads into `data/raw/` (git-ignored). Unit tests use synthetic rows only.
- Thresholds are learned on the normal-condition phases (before the first injected failure)
  at the 0.1% / 99.9% quantiles, then applied unchanged to the failure phase.
- **Detection delay** = first alarm run start - first flagged sample of the episode.
- **Lead time** is counted only when an alarm run starts before the episode *and* after the
  previous failure's window (its end plus 30 s), because the receiver recovers about 10 s
  after the label clears. An episode that starts while the previous alarm is still on is
  reported as *masked*, not as detected or missed.
- A precursor check compares how often the receiver's OSNR is abnormal in the minute before a
  failure with the 1% expected by chance.

## Consequences
- Anyone can reproduce the numbers, but CI cannot run the study (no data in the repo).
- If the repository becomes public, the derived results and attribution are fine to show; the
  data itself still is not redistributed. If the authors add a license, revisit this ADR.

## How we would know this was wrong
The upstream authors object, or add a license that allows redistribution (then a small sample
could be committed for tests). On the analysis side: a dataset with natural, unscheduled
degradation where a precursor is physically possible would need a different protocol.
