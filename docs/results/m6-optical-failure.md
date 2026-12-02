# M6 results: optical failure study (detection delay vs lead time)

Produced by `analysis/optical_failure_study.py` on 2026-12-02. Data: ARNO optical testbed failure datasets (Network-And-Services/optical-failure-dataset, commit 7f0e9c0), two Ericsson SPO 1400 transponders and four EDFA amplifiers over a 240 km line, sampled about every 3.5 s. Timestamps have 1 s resolution, so delays below one sample interval (3.5 s) are not meaningful.

Labels: the dataset flags rows taken while the first amplifier's input power is too low, i.e. while an injected attenuation step is active. A failure episode is a run of flagged first-amplifier samples.

## Hard failures

10 h: 6 h normal, 2 h random 0-18 dB attenuation changes every 10 s, then 2 h with an extra 25 dB step every 40 s that breaks the link for about 10 s.

| Measure | Value |
|---|---:|
| Rows | 65,733 |
| Duration | 9.93 h |
| Median sample interval (receiver) | 3.0 s |
| Normal-phase rows (thresholds learned here) | 53,336 |
| Normal-phase rows flagged as failure | 0 |
| Failure episodes in the failure phase (first amplifier) | 131 |
| Episode length, median | 9.5 s |
| Time between episode starts, median | 52 s |

What the receiver sees (failure-phase samples):

| Metric at the receiver | Normal phase, median | Inside failures, median |
|---|---:|---:|
| OSNR (dB) | 23.5 | 13.8 |
| BER | 8.22e-07 | 0 |

Alarms: a sample outside the 0.1% / 99.9% quantile of the normal phase; consecutive alarm samples form one run. A run that starts up to 30 s after a failure ends belongs to that failure (the receiver recovers later than the label). An episode is detected by the first run starting between 60 s before it (but after the previous failure's window) and 30 s after its first flagged sample; a negative delay would be a warning. An episode that starts while the previous failure's alarm is still on is *masked*.

| Detector | Threshold | Normal-phase alarm samples | Episodes detected | Delay, median (range) | Alarm before the start | Masked by previous alarm | False alarm runs |
|---|---:|---:|---:|---:|---:|---:|---:|
| receiver OSNR low | 11.9 | 0 of 8,884 | 130 of 131 | +6 s (+2 to +9) | 0 | 0 | 0 |
| receiver BER high | 0.0261 | 9 of 8,884 | 0 of 131 | n/a | 0 | 0 | 0 |
| first amplifier input power low | -35.9 | 0 of 8,895 | 131 of 131 | +0 s (+0 to +0) | 0 | 0 | 0 |

Recovery: after the label clears, the receiver's OSNR was back above 11.9 dB after 10 s (6 to 23) (median, range) over 130 episodes.

Precursor check: the receiver's OSNR was below the normal phase's 1st percentile (12.1 dB) in 16 of 530 samples (3.0%) taken in the 60 s before a failure (counting only samples more than 30 s after the previous failure ended), touching 10 of 131 episodes. By definition 1% of normal-phase samples are below it.

## Soft failures

8 h: 4 h of slow sinusoidal attenuation (about 0.5 dB a minute), then 4 h with an extra 10 dB step every 4 minutes; BER and OSNR degrade but the link stays up.

| Measure | Value |
|---|---:|
| Rows | 53,697 |
| Duration | 8.02 h |
| Median sample interval (receiver) | 3.0 s |
| Normal-phase rows (thresholds learned here) | 25,938 |
| Normal-phase rows flagged as failure | 0 |
| Failure episodes in the failure phase (first amplifier) | 46 |
| Episode length, median | 61.5 s |
| Time between episode starts, median | 302 s |

What the receiver sees (failure-phase samples):

| Metric at the receiver | Normal phase, median | Inside failures, median |
|---|---:|---:|
| OSNR (dB) | 25.4 | 18.3 |
| BER | 2.17e-07 | 0.000149 |

Alarms: a sample outside the 0.1% / 99.9% quantile of the normal phase; consecutive alarm samples form one run. A run that starts up to 30 s after a failure ends belongs to that failure (the receiver recovers later than the label). An episode is detected by the first run starting between 60 s before it (but after the previous failure's window) and 30 s after its first flagged sample; a negative delay would be a warning. An episode that starts while the previous failure's alarm is still on is *masked*.

| Detector | Threshold | Normal-phase alarm samples | Episodes detected | Delay, median (range) | Alarm before the start | Masked by previous alarm | False alarm runs |
|---|---:|---:|---:|---:|---:|---:|---:|
| receiver OSNR low | 24.6 | 1 of 4,328 | 46 of 46 | +6 s (+2 to +7) | 0 | 0 | 2 |
| receiver BER high | 3.34e-07 | 4 of 4,328 | 46 of 46 | +3 s (+0 to +7) | 0 | 0 | 0 |
| first amplifier input power low | -21 | 1 of 4,318 | 45 of 46 | +0 s (-58 to +0) | 8 | 0 | 26 |

Recovery: after the label clears, the receiver's OSNR was back above 24.6 dB after 10 s (9 to 13) (median, range) over 46 episodes.

Precursor check: the receiver's OSNR was below the normal phase's 1st percentile (24.7 dB) in 5 of 831 samples (0.6%) taken in the 60 s before a failure (counting only samples more than 30 s after the previous failure ended), touching 4 of 46 episodes. By definition 1% of normal-phase samples are below it.

