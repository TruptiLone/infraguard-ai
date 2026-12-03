# ADR-014: Correlate alerts by shared links in the inventory, not by hop radius

- Status: accepted
- Date: 2026-12-03
- Milestone: M7

## Context
One failure causes several alerts: a spine that dies makes every leaf report a port down and
the spine itself go silent. An operator should see one incident, with the spine named as the
likely root cause, not twenty alerts. Two unrelated failures that happen at the same time must
stay two incidents; merging them hides one of them (a *missed fault*).

The plan was to group alerts whose devices are within N hops of each other (a BFS radius over
the topology graph) inside a time window. The fabric is a leaf-spine (Clos) network, where
every leaf is one hop from every spine.

## Options considered
1. **Time only**: group anything within the window. Trivial, and a baseline.
2. **Hop radius**: group alerts on devices within 1 hop. Simple and the usual first idea.
3. **Shared links**: each alert *touches* inventory links. A port alert touches the link that
   port belongs to; a silent or unreachable device touches all of its links; other device
   alerts touch only their device. Alerts that touch a common link (or the same device) are
   related.

## Decision
Option 3 by default, with 1 and 2 kept as measured baselines (`relate="time" | "hops"`).
Measured on scripted scenarios (52 devices, 5 seeds x 24 h, 10 noise alerts/h; window 120 s,
resolve after 10 quiet minutes, fixed before the first run;
[results](../results/m7-correlation.md)):

| Faults/h | Missed faults: links | hops | time |
|---:|---:|---:|---:|
| 2 | 0.4% | 7.5% | 7.5% |
| 10 | 3.9% | 36.8% | 36.8% |
| 30 | 13.9% | 74.4% | 74.4% |

In a Clos fabric a 1-hop radius chains through the spines, so it behaves exactly like "time
only". Link footprints keep unrelated faults apart and picked the right root device for
1,153 of 1,153 fault-led incidents at 10 faults/h.

Other choices:
- **Deterministic IDs.** An alert ID hashes device, port, kind and time; an incident ID hashes
  its first alert. Alerts are processed in (time, alert ID) order, so a replay, a restart or a
  shuffled input rebuilds the same incidents with the same IDs (463 of 463 in the check).
- **Merging.** If one alert relates to two open incidents, the younger merges into the older
  (state `merged`, `merged_into` set). The older ID survives, so links to it stay valid.
- **Root cause** is the device with the smallest total hop distance to the alerting devices,
  among those devices and their neighbours (ties by name).
- **Stateless service.** Each cycle re-correlates the last 24 h of health transitions from
  scratch and upserts what changed. Nothing in memory needs recovering after a crash.

## Consequences
- The correlator needs a correct inventory. A port missing from it falls back to a
  port-only footprint, which never joins the other end of the link.
- The link mode gives lower alert reduction than hop or time mode (4.2 vs 6.4 alerts per
  fault-led incident at 10 faults/h). That is the price of not hiding faults.
- Re-correlating 24 h each cycle is cheap at this scale (0.97 s for five 24 h scenarios with
  6,058 alerts in total, at 10 faults/h), but grows with alert volume; incremental
  correlation is the next step if it shows up in `infraguard_correlation_cycle_seconds`.

## How we would know this was wrong
Real incidents where one failure's alerts do not share links (for example a routing problem
that shows up far from its cause), or a missed-fault rate on real data well above the
scripted one. Then add relation rules for those alert kinds rather than widening the radius.
