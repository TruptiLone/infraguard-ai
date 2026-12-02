# InfraGuard AI

Network hardware fleet telemetry, anomaly detection and configuration security platform.

InfraGuard ingests switch, router and optical telemetry, detects degradation and unexpected
configuration changes, correlates faults over the network topology, and serves device health
through an API and Grafana dashboards. It is a portfolio project built to production
engineering standards: versioned schemas, idempotent processing, tested failure handling,
CI on every push, and benchmarks that report only measured numbers.

> Status: **M6, optical degradation study.** The local stack ingests the seeded simulator and a
> public Cisco IOS-XR telemetry dataset (8.0 million events, 15 devices), computes per-series
> features with Spark Structured Streaming, judges every device's health every 10 s, and shows
> fleet and pipeline health in Grafana. M5 compares rule, statistical and Isolation Forest
> detectors under one leakage-free protocol, tracks them in MLflow, and batch-scores interfaces
> in Spark with a rule fallback. M6 measures detection delay and lead time on a public optical
> testbed dataset. Later milestones are planned, not built.

## Key findings

Measured while building, with evidence and decisions in [docs/OBSERVATIONS.md](docs/OBSERVATIONS.md):

- The router's own traffic-rate field took **71 s** to show a port outage; a rate computed from
  byte counters showed it in **10 s**, so detection uses counter-derived rates.
- The `carrier-transitions` (link flap) counter never changed on any of **638** interfaces, so
  flaps are detected from interface state and BGP session counts instead.
- Replaying the dataset in file order made the stream job drop **55%** of rows as late, because
  the file is grouped by sensor path; replaying in event-time order dropped **0**.
- Under one fixed protocol (time split, event-level matching), the up-to-down state rule caught
  **6 of 6** labelled link events with **0** false alarms; a z-score caught 1, a level rule 6
  with 1,425 false episodes, and an Isolation Forest 2, with **93 of its 95** alarms on
  management ports. The model is registered and scored, but the rule stays the alert.
- On an optical testbed, receiver alarms caught injected failures **3-6 s** after they began
  with no false alarms, but gave **no** warning beforehand; during loss of signal the
  transponder reports BER = **0**, so a BER-high alarm missed all 131 hard failures.
- A crash between the database write and the Kafka offset commit produced **0** duplicate rows
  (tested), thanks to deterministic event IDs.
- One ingest worker stored the 8.0 M-event dataset at **3,282 events/s** with one INSERT per
  row; bulk-loading each batch with `COPY` raised that to **16,405 events/s** (5.0x).

## Architecture (local MVP)

```mermaid
flowchart LR
  SIM[Simulator / dataset replay] --> K[Kafka KRaft]
  GNMI[gNMI collector - M8] -.-> K
  K --> ING[Ingest consumer - M1]
  K --> SP[Spark Structured Streaming - M3]
  ING --> DB[(TimescaleDB)]
  SP --> DB
  SP --> PQ[(Parquet archive)]
  PQ --> SC[Spark batch scoring - M5]
  MLF[(MLflow registry - M5)] --> SC
  SC --> DB
  DB -.-> COR[Topology correlation - M7]
  DB --> HL[Health service - M4]
  HL --> DB
  DB --> API[FastAPI]
  DB --> G[Grafana - M4]
  ING -. metrics .-> P[Prometheus - M4]
  HL -. metrics .-> P
  API -. metrics .-> P
  P --> G
```

Solid lines are built (M1-M5); dotted arrows into later-milestone boxes are planned. The
`metrics` arrows are Prometheus scrapes.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker.

```bash
make install            # pinned deps + pre-commit hooks
make check              # lint, type check, unit tests
make test-integration   # real Kafka + TimescaleDB in containers
make up && make demo    # run the stack and query live simulated telemetry and fleet health
make down
```

While the stack runs: API docs at http://localhost:8000/docs, Grafana at
http://localhost:3000 (NOC and platform dashboards), Prometheus at http://localhost:9090.

### Real data

```bash
make data           # fetch + SHA-256 verify the Cisco port-flap dataset
make replay-cisco   # stream it through Kafka into TimescaleDB
make eda            # regenerate docs/results/m2-cisco-portflap-eda.md
make bench-spark    # run the Spark feature job on it (stack up) -> docs/results/m3-*
make train          # compare detectors, log to MLflow, register the model -> docs/results/m5-*
make optical        # fetch the optical failure datasets and run the M6 study -> docs/results/m6-*
```

Dataset: [cisco-ie/telemetry](https://github.com/cisco-ie/telemetry), scenario 4, used under
CDLA-Permissive-1.0. Findings so far are in
[docs/results/m2-cisco-portflap-eda.md](docs/results/m2-cisco-portflap-eda.md).

## Milestones

| # | Milestone | Status |
|---|---|---|
| M0 | Repo foundation: tooling, CI, ADRs | done |
| M1 | Vertical slice: simulator -> Kafka -> TimescaleDB -> API | done |
| M2 | Cisco telemetry dataset ingestion and EDA | done |
| M3 | Spark Structured Streaming features | done |
| M4 | Device health state machine and observability | done |
| M5 | Detection baseline and ML with MLflow | in review |
| M6 | Optical degradation study | in review |
| M7 | Topology incident correlation, incident workflows on Temporal | planned |
| M8 | gNMI collection (Containerlab) and config security | planned |
| M9 | Kubernetes, security hardening, CI/CD | planned |
| M10 | Reliability experiments, load tests, AWS validation | planned |
| M11 | AgenticOps: specialist agents over the API, human-approved fixes | planned |

## Repository layout

```text
src/infraguard/   one package, a subpackage per service
tests/            unit / integration / e2e / resilience
docs/adr/         architecture decision records
docs/learning/    concept notes written per milestone
docs/results/     measured results, each with machine, workload and date
monitoring/       Prometheus config and alert rules, Grafana dashboards as code
benchmarks/       scripts that produce docs/results
```

## Honesty policy

All numbers in this repository are either labelled **proposed target** or are measured results
with the machine, workload and date next to them. Datasets are public and used under their
licenses; use of the Cisco public telemetry dataset does not imply any affiliation with Cisco.
The ARNO optical failure dataset has no license file upstream, so it is downloaded for local
analysis only and never committed; only derived statistics are published, with attribution
(ADR-013).

## License

MIT
