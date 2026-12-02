# M5 results: detectors on the Cisco port-flap data

Produced by `python -m infraguard.ml.train` on 2026-12-02. Machine: x86_64, 4 vCPUs, Python 3.12.3. Data: cisco-ie/telemetry scenario 4, interface state and byte/error counters of every interface, as one feature row per interface per 10 s.

## Split and protocol

| | Train | Test |
|---|---:|---:|
| Period (UTC) | 17:08:50 to 17:13:30 | 17:13:30 to 18:09:00 |
| Feature rows | 17,651 | 212,702 |
| Interfaces | 638 | 638 |
| Labelled events | 0 | 6 |

The split is by time: the forest only sees data from before the first labelled event, and its threshold is the 99.9th percentile of its training scores, fixed without labels. Rules have no training. All detectors are scored on the test period only. An alert matches an event when it is on either end of the affected link and starts within 90 s of the labelled start-to-end window (labels are rounded to the minute). Alerts on one interface less than 60 s apart count as one episode.

## Results on the test period

| Detector | Events detected | Episode precision | Alert episodes | False episodes | False per device-day | Median delay |
|---|---:|---:|---:|---:|---:|---:|
| state_rule | 6 of 6 | 1.00 | 10 | 0 | 0.0 | -5 s |
| zscore | 1 of 6 | 0.01 | 169 | 168 | 289.7 | +0 s |
| level | 6 of 6 | 0.01 | 1436 | 1425 | 2457.5 | +5 s |
| iforest | 2 of 6 | 0.02 | 95 | 93 | 160.4 | +140 s |

Device-days evaluated: 0.580 (15 devices over 56 minutes), so one false episode is 1.7 per device-day. Rates from under an hour of one lab are not a fleet false-alarm rate.

## Detection delay per event

| Event | Kind | Labelled start | state_rule | zscore | level | iforest |
|---|---|---|---:|---:|---:|---:|
| pf-1 | transceiver_pull | 17:15 | -10 s | +0 s | +0 s | missed |
| pf-2 | transceiver_pull | 17:21 | +0 s | missed | +10 s | missed |
| pf-3 | admin_down | 17:28 | -10 s | missed | -40 s | missed |
| pf-4 | admin_down | 17:35 | -50 s | missed | -40 s | +230 s |
| pf-5 | fiber_pull | 17:43 | +180 s | missed | +190 s | +50 s |
| pf-6 | fiber_pull | 17:48 | +200 s | missed | +210 s | missed |

## Where the alert episodes are

Management ports (`MgmtEth...`) carry the routers' own management and telemetry traffic, not the data-plane links the labels are about.

| Detector | Episodes on management ports | Interfaces with any episode |
|---|---:|---:|
| state_rule | 0 of 10 | 3 |
| zscore | 0 of 169 | 26 |
| level | 3 of 1436 | 258 |
| iforest | 93 of 95 | 17 |

In the training rows, 39% show a port that is down (unused ports are down all the time), so to an unsupervised model a down port is not unusual. Of the 10 test rows where a port went from up to down, the forest flagged 0.

## Isolation Forest

| Setting | Value |
|---|---|
| n_estimators | 200 |
| max_samples | 256 |
| train_alert_rate | 0.001 |
| random_state | 7 |
| features | oper_up, in_rate_log, out_rate_log, in_z, out_z, in_ratio, out_ratio, err_rate_log |
| score threshold | 0.7764 |
| fit time | 282 ms on 17,651 rows |
| scoring time | 707 ms on 212,702 rows |
| MLflow registered model | `infraguard-iforest` version 1, alias `champion` |
