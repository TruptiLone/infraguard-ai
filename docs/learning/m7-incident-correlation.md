# M7 learning note: incident correlation and incident workflows

## What M7 adds
- `infraguard.topology`: the fabric as a NetworkX graph built from an inventory (JSON file or
  the simulator's topology): neighbours, the peer of a port, hop distance, BFS radius.
- `infraguard.correlation`: alerts from health transitions, a deterministic correlator with
  three relation modes, scripted fault scenarios with ground truth, an evaluator, and a
  service that stores incidents (migration 0005) every 10 s
  ([ADR-014](../adr/014-topology-incident-correlation.md)).
- `GET /api/v1/incidents` and `GET /api/v1/incidents/{id}` (alerts plus the audit log).
- `infraguard.workflows`: a Temporal incident-response workflow with human approval, and a
  scheduled retrain workflow ([ADR-015](../adr/015-temporal-incident-workflows.md)).
- `benchmarks/correlation_scenarios.py` (`make bench-correlation`) and
  [`docs/results/m7-correlation.md`](../results/m7-correlation.md).

## Concepts to be able to explain
- **Alert vs incident.** An alert is one symptom on one device. An incident is one problem
  an operator works on. Correlation turns many alerts into few incidents.
- **Alert reduction and missed faults pull in opposite directions.** Group more and there is
  less to look at, but two real failures can land in one incident and one of them is never
  seen. Report both, always. A tool that only reports reduction can reach any number by
  grouping everything.
- **Why a hop radius fails in a Clos fabric.** Every leaf connects to every spine, so every
  device is within two hops of every other. Leaf-01's alert relates to spine-01; a later
  alert on leaf-07 also relates to spine-01; the incident grows until everything that
  happened in the window is in it. Measured: the 1-hop mode misses exactly as many faults as
  ignoring topology.
- **Link footprints.** Ask "what physical thing could this alert be about?" A port-down
  alert is about one cable, so it touches one link. A silent device is about the device and
  every cable on it. Two alerts are about the same problem if they touch the same thing.
- **Ground truth for evaluation.** The scenario generator knows which fault caused each alert
  and keeps it aside. The correlator never sees it; the evaluator compares the two.
- **Deterministic IDs.** IDs are hashes of content, not counters or random UUIDs, so a replay
  or a restarted service produces the same IDs and upserts are idempotent (as in ADR-003).
- **Durable execution (Temporal).** A workflow is code whose every step result is recorded
  in a history on the Temporal server. If the worker dies, another worker replays the
  history to rebuild the state and continues; a 4-hour timer keeps counting. This is why
  workflow code may not do I/O or read the clock directly: replay must take the same path.
  Activities do the I/O and are retried.
- **Signals and queries.** A signal sends data into a running workflow (the approval); a
  query reads its state (`status`) without changing it.
- **Human in the loop.** The workflow can propose, but only a named person can approve, and
  silence means escalation, not consent.

## What we measured (2026-12-02/03)
- At 10 faults/h on a 52-device fabric (5 seeds x 24 h, plus 10 noise alerts/h): link
  correlation missed **47 of 1,200** faults (3.9%) with **4.21** alerts per fault-led
  incident; hop and time modes missed **441 of 1,200** (36.8%) with 6.40.
- Link mode named the failed device or link end as root cause in **1,153 of 1,153**
  fault-led incidents, and kept **1,166 of 1,200** noise alerts in incidents of their own.
- At 30 faults/h link mode misses 13.9% (hop: 74.4%); at 2 faults/h 0.4% (hop: 7.5%).
- Shuffled input with 50 duplicates rebuilt **463 of 463** incident IDs.
- Local end-to-end run (TimescaleDB in Docker, Temporal dev server, worker and correlation
  service from the source tree): a link failure injected as two health transitions became one
  incident within one cycle, its workflow started, and an approval sent during the settle
  period was applied after the proposal. See the PR description for the audit log.

## Questions to test yourself
1. Why does the 1-hop mode give the *same* missed-fault count as time-only grouping here?
2. A host is single-homed to leaf-03, and leaf-03 dies. Which alerts appear, and which
   tokens make them one incident?
3. Why does the incident workflow wait 120 s before reading the incident?
4. What happens if two people approve and reject at the same moment?
5. Why is "no health data after the fix" reported as not fixed?
6. What would break if the workflow called `datetime.now()` instead of `workflow.now()`?
