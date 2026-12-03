# M8 results: gNMI collector and configuration snapshots

Two sources, both produced by `benchmarks/gnmi_collector.py`:

1. **Local lab devices** (`make lab-gnmi`): in-process gNMI servers that behave like a switch
   (OpenConfig paths), run in a separate process on the same machine as the collector. They
   measure the collector's cost and recovery, not any vendor's behaviour.
2. **Nokia SR Linux 24.10.1** in Containerlab (one spine, two leaves), deployed by the
   `gNMI lab` GitHub Actions workflow on a hosted runner (run 47011896166). This is the
   real-device check: paths, encodings, TLS, configuration Get, an out-of-band change and a
   gNMI server restart.

## 1a. Local lab: 20 devices x 32 interfaces

Produced by `benchmarks/gnmi_collector.py local` on 2026-12-03 01:04 UTC. Machine: x86_64, 4 vCPUs, Python 3.12.3.

Workload: 20 lab devices x 32 interfaces in a separate process, OpenConfig paths, JSON_IETF encoding.

**Streaming phase** (60 s, sample interval 1 s)

| Measure | Value |
|---|---:|
| Targets streaming | 20 of 20 |
| Connect to first data, median / max | 0.08 s / 0.12 s |
| Events produced | 193,582 (3,226/s) |
| Collector CPU | 5.3 s (9% of one core) |
| CPU per 1,000 events | 27.32 ms |
| Leaves with no mapping rule | 0 (0 paths) |
| Values rejected (unparseable or invalid) | 0 |

Metrics seen: `cpu_utilization` 1,191, `interface_crc_errors` 38,112, `interface_in_errors` 38,112, `interface_in_octets` 38,112, `interface_oper_up` 640, `interface_out_octets` 38,112, `optical_rx_power` 38,112, `temperature` 1,191

**Configuration snapshots** (Get, read twice 2 s apart)

| Device | Hash | Same hash on re-read | Size | Policy: violation / pass / unknown |
|---|---|---|---:|---|
| lab-001 | `3316d7da9fe9` | True | 3,391 B | 0 / 6 / 0 |
| lab-002 | `3f3d737d5543` | True | 3,391 B | 0 / 6 / 0 |
| lab-003 | `08010ed424f9` | True | 3,391 B | 0 / 6 / 0 |

**All 20 devices down for 10 s, then back** (backoff 1 s doubling to 60 s, full jitter)

Back to streaming after the devices returned: median 6.5 s, p95 28.1 s, max 28.4 s; 20 of 20 recovered within 180 s. Connection attempts per session during the outage and recovery: median 6, max 7.


## 1b. Local lab: 100 devices x 32 interfaces

Produced by `benchmarks/gnmi_collector.py local` on 2026-12-03 01:07 UTC. Machine: x86_64, 4 vCPUs, Python 3.12.3.

Workload: 100 lab devices x 32 interfaces in a separate process, OpenConfig paths, JSON_IETF encoding.

**Streaming phase** (60 s, sample interval 1 s)

| Measure | Value |
|---|---:|
| Targets streaming | 100 of 100 |
| Connect to first data, median / max | 0.30 s / 0.50 s |
| Events produced | 942,800 (15,713/s) |
| Collector CPU | 24.7 s (41% of one core) |
| CPU per 1,000 events | 26.19 ms |
| Leaves with no mapping rule | 0 (0 paths) |
| Values rejected (unparseable or invalid) | 0 |

Metrics seen: `cpu_utilization` 5,800, `interface_crc_errors` 185,600, `interface_in_errors` 185,600, `interface_in_octets` 185,600, `interface_oper_up` 3,200, `interface_out_octets` 185,600, `optical_rx_power` 185,600, `temperature` 5,800

**Configuration snapshots** (Get, read twice 2 s apart)

| Device | Hash | Same hash on re-read | Size | Policy: violation / pass / unknown |
|---|---|---|---:|---|
| lab-001 | `3316d7da9fe9` | True | 3,391 B | 0 / 6 / 0 |
| lab-002 | `3f3d737d5543` | True | 3,391 B | 0 / 6 / 0 |
| lab-003 | `08010ed424f9` | True | 3,391 B | 0 / 6 / 0 |

**All 100 devices down for 10 s, then back** (backoff 1 s doubling to 60 s, full jitter)

Back to streaming after the devices returned: median 4.0 s, p95 12.3 s, max 16.1 s; 100 of 100 recovered within 180 s. Connection attempts per session during the outage and recovery: median 6, max 8.


## 2. Containerlab, Nokia SR Linux (GitHub-hosted runner)

Produced by `benchmarks/gnmi_collector.py targets` on 2026-12-03 01:30 UTC. Machine: x86_64, 2 vCPUs, Python 3.12.16.

All 3 devices answered gNMI Capabilities 0 s after the benchmark started; encodings offered: ASCII, JSON_IETF, PROTO, vendor-42, vendor-43, vendor-44, vendor-45, vendor-46, vendor-47, vendor-48, vendor-49, vendor-50, vendor-52, vendor-53.

Workload: 3 devices from `lab/targets.json` (profile srl-native, TLS skip-verify).

**Streaming phase** (60 s, sample interval 10 s)

| Measure | Value |
|---|---:|
| Targets streaming | 3 of 3 |
| Connect to first data, median / max | 0.09 s / 0.11 s |
| Events produced | 465 (8/s) |
| Collector CPU | 0.1 s (0% of one core) |
| CPU per 1,000 events | 194.88 ms |
| Leaves with no mapping rule | 462 (11 paths) |
| Values rejected (unparseable or invalid) | 0 |

Metrics seen: `cpu_utilization` 18, `interface_crc_errors` 42, `interface_in_drops` 42, `interface_in_errors` 42, `interface_in_octets` 42, `interface_oper_up` 153, `interface_out_drops` 42, `interface_out_errors` 42, `interface_out_octets` 42

Most frequent unmapped paths: `/interface/statistics/in-packets` (42), `/interface/statistics/in-unicast-packets` (42), `/interface/statistics/in-broadcast-packets` (42), `/interface/statistics/in-multicast-packets` (42), `/interface/statistics/out-packets` (42), `/interface/statistics/out-mirror-octets` (42), `/interface/statistics/out-unicast-packets` (42), `/interface/statistics/out-broadcast-packets` (42)

**Configuration snapshots** (Get, read twice 2 s apart)

| Device | Sections | Hash | Same hash on re-read | Size | Policy: violation / pass / unknown |
|---|---|---|---|---:|---|
| spine-01 | /interface, /system | `eb6b5a7d09d1` | True | 9,201 B | 0 / 0 / 6 |
| leaf-01 | /interface, /system | `47de37e597df` | True | 9,145 B | 0 / 0 / 6 |
| leaf-02 | /interface, /system | `53f96ddb5738` | True | 9,145 B | 0 / 0 / 6 |

**Out-of-band change on leaf-01** (`sudo docker exec clab-infraguard-leaf-01 sr_cli --candidate-mode --commit-at-end 'set / interface ethernet-1/49 description changed-out-of-band'`, exit 0)

Hash before `47de37e597df`, after `5e4d314e0b75`; 1 change(s): added `/interface[name=ethernet-1/49]/description`

**Device restart: leaf-02** (`sudo docker exec clab-infraguard-leaf-02 sr_cli 'tools system app-management application mgmt_server restart'`)

Stream lost after 2.7 s; streaming again after 6.0 s; 3 connection attempts in total, 0 stale detections. Last error before recovery: `None`.

Runner: 2 vCPUs, 7.9 GB RAM, of which about 4.9 GB were in use with the three nodes running.

## What the SR Linux runs found (and what changed because of them)

The first two lab runs failed or reported wrong data. Each problem was fixed and is now
covered by a test that does not need SR Linux:

| Run | What happened | Fix |
|---|---|---|
| 47008528498 | Containerlab rejected the node type `ixr-d2l` | use `ixrd2l` / `ixrd3l` |
| 47009366165 | `Capabilities` listed encodings the gNMI spec does not define (42-53); naming them crashed the benchmark, and the job still showed green because `tee` hid the exit code | report unknown encodings as `vendor-N`; `set -o pipefail` |
| 47009778354 | SR Linux answers every `Get` at the root path with the container inside the JSON. Both answers (`/system`, `/interface`) were stored under `/`, so one overwrote the other, and diff paths started with `//` | split root answers by their top-level container (`test_get_config_splits_answers_given_at_the_root`) |
| 47009778354 | The OpenConfig policy rules, run on SR Linux's native config, reported 1 violation and 5 unknown per device. A verdict from rules written for another model cannot be trusted | rules run only on OpenConfig; on any other model all six are *unknown* |
| 47009778354 | `docker restart` of a node: the gNMI server refused connections for the full 600 s that we waited (25 attempts). The cause was not investigated; a container restart outside Containerlab may not restore what Containerlab set up at deploy | restart only the device's gNMI server (`mgmt_server`) instead: the stream was back 6.0 s later |
| 47009778354 | `in-fcs-error-packets` was unmapped | mapped to `interface_crc_errors` |

## Reading the numbers

- **Cost.** About 26-27 ms of collector CPU per 1,000 events at 20 and at 100 devices (the
  lab devices were sending in the same machine). 15,700 events/s used 41% of one core.
  At SR Linux's 10 s sampling, three devices are a negligible load; the per-event figure is
  not meaningful there (0.1 s of CPU over 465 events is mostly idle overhead).
- **Recovery.** After all devices were down for 10 s, 20 of 20 and 100 of 100 sessions came
  back, the slowest after 28 s and 16 s. With full jitter, reconnects spread over seconds
  instead of arriving together; the price is that some sessions wait longer than needed.
- **Snapshots are stable.** Reading each configuration twice gave the same hash on every
  device (lab and SR Linux), so the canonical form removed everything that changes by
  itself. One out-of-band change on SR Linux gave exactly one diff entry, at the right path.
- **Coverage.** SR Linux sent 11 statistics leaves that no rule maps (packet counts by type,
  mirror octets). They are counted, not guessed; add rules when a detector needs them.
