# InfraGuard AI

Network hardware fleet telemetry, anomaly detection and configuration security platform.

InfraGuard ingests switch, router and optical telemetry, detects degradation and unexpected
configuration changes, correlates faults over the network topology, and serves device health
through an API and Grafana dashboards. It is a portfolio project built to production
engineering standards: versioned schemas, idempotent processing, tested failure handling,
CI on every push, and benchmarks that report only measured numbers.

> Status: **M1, first vertical slice.** Simulator, Kafka, ingest with DLQ, TimescaleDB and the
> read API run locally with `make up`. Later milestones are planned, not built.

## Architecture (local MVP)

```mermaid
flowchart LR
  SIM[Simulator / dataset replay] --> K[Kafka KRaft]
  GNMI[gNMI collector - M8] -.-> K
  K --> ING[Ingest consumer - M1]
  K -.-> SP[Spark Structured Streaming - M3]
  SP -.-> ML[ML + topology correlation - M5..M8]
  ING --> DB[(TimescaleDB)]
  SP -.-> DB
  ML -.-> DB
  DB --> API[FastAPI]
  DB -.-> G[Grafana - M4]
```

Solid lines are the first vertical slice (M1); dotted lines arrive in later milestones.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker.

```bash
make install            # pinned deps + pre-commit hooks
make check              # lint, type check, unit tests
make test-integration   # real Kafka + TimescaleDB in containers
make up && make demo    # run the stack and query live simulated telemetry
make down
```

API docs are at http://localhost:8000/docs while the stack runs.

## Milestones

| # | Milestone | Status |
|---|---|---|
| M0 | Repo foundation: tooling, CI, ADRs | done |
| M1 | Vertical slice: simulator -> Kafka -> TimescaleDB -> API | in review |
| M2 | Cisco telemetry dataset ingestion and EDA | planned |
| M3 | Spark Structured Streaming features | planned |
| M4 | Device health state machine and observability | planned |
| M5 | Detection baseline and ML with MLflow | planned |
| M6 | Optical degradation study | planned |
| M7 | Topology incident correlation | planned |
| M8 | gNMI collection (Containerlab) and config security | planned |
| M9 | Kubernetes, security hardening, CI/CD | planned |
| M10 | Reliability experiments, load tests, AWS validation | planned |

## Repository layout

```text
src/infraguard/   one package, a subpackage per service
tests/            unit / integration / e2e / resilience
docs/adr/         architecture decision records
docs/learning/    concept notes written per milestone
```

## Honesty policy

All numbers in this repository are either labelled **proposed target** or are measured results
with the machine, workload and date next to them. Datasets are public and used under their
licenses; use of the Cisco public telemetry dataset does not imply any affiliation with Cisco.

## License

MIT
