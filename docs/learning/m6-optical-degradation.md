# M6 learning note: optical degradation, detection delay and lead time

## What M6 adds
- A pinned, checksum-verified download of the ARNO optical failure datasets
  (`make data-optical`), used locally only because the upstream repository has no license
  ([ADR-013](../adr/013-optical-dataset-use-and-lead-time-protocol.md)).
- `infraguard.ml.optical`: loading, failure episodes, and alarm matching that keeps
  *detection delay* and *lead time* apart, with unit tests on synthetic rows.
- `analysis/optical_failure_study.py` (`make optical`) and the write-up in
  [`docs/results/m6-optical-failure.md`](../results/m6-optical-failure.md).

## Concepts to be able to explain
- **An optical line.** A transponder turns data into light on one wavelength; amplifiers
  (EDFAs) boost the light every ~80 km; the far transponder turns it back into data. Here:
  SPO1 → switch → Ampli1..Ampli4 over 240 km → SPO2.
- **OSNR** (optical signal-to-noise ratio, dB): how far the signal stands above amplifier
  noise. Like hearing a voice in a noisy room: lower OSNR, harder to understand.
- **BER** (bit error rate, before error correction): the share of bits received wrong.
  Coherent transponders correct a lot of errors, so a rising BER is a warning before traffic
  is lost.
- **Hard vs soft failure.** Hard: the light is attenuated so much the link drops (loss of
  signal). Soft: the signal degrades (BER up, OSNR down) but traffic still flows.
- **Detection delay vs lead time.** Delay is how late you notice a failure that has started.
  Lead time is how early you were warned *before* it started. A smoke alarm has a detection
  delay; a forecast of a storm has lead time. Mixing the two is the most common way failure
  "prediction" results are overstated.
- **Loss of signal can look like perfection.** When the light is gone, this receiver reports
  BER = 0 and OSNR = 0. A "BER too high" alarm therefore never fires on a hard failure; you
  need a loss-of-signal or OSNR check as well. Always look at what a sensor reports when the
  thing it measures disappears.

## What we measured (2026-12-02)
- **Hard failures** (131 episodes of ~10 s, every ~52 s): receiver OSNR-low alarms caught
  **130 of 131**, median **+6 s** after the label, with **0** false alarm runs; the BER-high
  alarm caught **0**, because BER reads 0 during loss of signal.
- **Soft failures** (46 episodes of ~60 s, every ~5 min): BER-high caught **46 of 46** at a
  median **+3 s** with **0** false runs; OSNR-low 46 of 46 at +6 s with 2 false runs.
- **No lead time**: no receiver alarm started before any failure, once a previous failure's
  recovery is excluded. In the minute before failures, the receiver's OSNR was abnormal in
  3.0% (hard) and 0.6% (soft) of samples, against 1% by chance. That is no usable precursor,
  as expected for injected steps.
- The receiver **lags** the label: it reacts a few seconds after the first amplifier, and
  recovers a median **10 s** after the label clears. Ignoring that lag made an earlier draft of
  the analysis report "warnings" 45 s ahead, which were really the previous failure's tail.
- A fixed threshold on the first amplifier's input power raised **26** false alarm runs in the
  soft dataset, because the slow sinusoidal drift kept going and crossed the threshold learned
  in the normal phase. Static thresholds on drifting signals need a baseline that moves.

## Questions to test yourself
1. Why can a scheduled attenuation step never have real lead time?
2. Why does the BER-high alarm work on soft failures but miss every hard failure?
3. What went wrong in the first draft that showed 45 s "warnings", and how does the protocol
   prevent it now?
4. What would you need from a dataset to study real failure prediction?
