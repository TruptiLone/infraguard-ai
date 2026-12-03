# InfraGuard AI

Network hardware fleet telemetry, anomaly detection and configuration security platform.

InfraGuard ingests switch, router and optical telemetry, detects degradation and unexpected
configuration changes, correlates faults over the network topology, and serves device health
through an API and Grafana dashboards. It is a portfolio project built to production
engineering standards: versioned schemas, idempotent processing, tested failure handling,
CI on every push, and benchmarks that report only measured numbers.

> Status: **M9, Kubernetes, security hardening and CI/CD.** The local stack ingests the seeded simulator and a
> public Cisco IOS-XR telemetry dataset (8.0 million events, 15 devices), computes per-series
> features with Spark Structured Streaming, judges every device's health every 10 s, and shows
> fleet and pipeline health in Grafana. M5 compares rule, statistical and Isolation Forest
> detectors under one leakage-free protocol, tracks them in MLflow, and batch-scores interfaces
> in Spark with a rule fallback. M6 measures detection delay and lead time on a public optical
> testbed dataset. M7 groups alerts into incidents over the network topology and runs each
> incident's response (evidence, proposal, human approval, dry-run fix, verification) as a
> Temporal workflow. M8 streams telemetry from devices over gNMI (lab devices locally, Nokia
> SR Linux in a Containerlab job in CI) and checks every device's configuration against an
> approved baseline and security policy. M9 adds API keys, Kafka with TLS, a user per service
> and least-privilege ACLs, Kubernetes manifests checked on a kind cluster in CI, image
> vulnerability scans with an SBOM, and a threat model. Later milestones are planned, not built.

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
- Grouping alerts by a 1-hop radius in a leaf-spine fabric hid **36.8%** of real faults inside
  other faults' incidents (10 faults/h, scripted); grouping alerts that touch the same
  inventory link hid **3.9%** and named the right root device in **1,153 of 1,153** cases.
- Against real Nokia SR Linux devices (Containerlab in CI), the gNMI collector streamed from
  **3 of 3** nodes, came back **6.0 s** after a gNMI server restart, and an out-of-band change
  produced exactly **1** config diff entry. The real devices also exposed two bugs our own lab
  device could not: root-path Get answers that overwrote each other, and a policy verdict from
  reading a vendor model as OpenConfig.
- On a kind cluster in CI, replacing both API pods under steady load answered **1,641 of 1,641**
  requests; NetworkPolicies stopped unlabelled pods from even connecting to TimescaleDB and
  Kafka, and Kafka refused each service everything outside its role (tested).
- A crash between the database write and the Kafka offset commit produced **0** duplicate rows
  (tested), thanks to deterministic event IDs.
- One ingest worker stored the 8.0 M-event dataset at **3,282 events/s** with one INSERT per
  row; bulk-loading each batch with `COPY` raised that to **16,405 events/s** (5.0x).

## Architecture (local MVP)

```mermaid
flowchart LR
  SIM[Simulator / dataset replay] --> K[Kafka KRaft]
  DEV[Network devices / Containerlab SR Linux] -- gNMI Subscribe --> GNMI[gNMI collector - M8]
  GNMI --> K
  GNMI -- status --> DB
  DEV -- gNMI Get --> SEC[Config security - M8]
  SEC --> DB
  K --> ING[Ingest consumer - M1]
  K --> SP[Spark Structured Streaming - M3]
  ING --> DB[(TimescaleDB)]
  SP --> DB
  SP --> PQ[(Parquet archive)]
  PQ --> SC[Spark batch scoring - M5]
  MLF[(MLflow registry - M5)] --> SC
  SC --> DB
  DB --> COR[Topology correlation - M7]
  COR --> DB
  COR -- new incident --> TMP[Temporal incident workflows - M7]
  TMP -- evidence, audit log --> DB
  DB --> HL[Health service - M4]
  HL --> DB
  DB --> API[FastAPI]
  DB --> G[Grafana - M4]
  ING -. metrics .-> P[Prometheus - M4]
  HL -. metrics .-> P
  COR -. metrics .-> P
  GNMI -. metrics .-> P
  SEC -. metrics .-> P
  API -. metrics .-> P
  P --> G
```

Solid lines are built (M1-M9); dotted arrows into later-milestone boxes are planned. The
`metrics` arrows are Prometheus scrapes.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker.

```bash
make install            # pinned deps + pre-commit hooks
make check              # lint, type check, unit tests
make test-integration   # real Kafka + TimescaleDB in containers
make up && make demo    # dev certs, run the stack, query live telemetry with the local API key
make down
```

While the stack runs: API docs at http://localhost:8000/docs, Grafana at
http://localhost:3000 (NOC and platform dashboards), Prometheus at http://localhost:9090.

Every `/api/v1` request needs an API key (`X-API-Key`). The local stack trusts the key
`ig_local_dev-only-key`; make your own with `uv run python -m infraguard.api new-key --name you`
and put the printed entry in `INFRAGUARD_API_KEYS`. Kafka requires TLS and a password for
every service; tools you run on your machine read theirs from `.env` (copy `.env.example`).

### Real data

```bash
make data           # fetch + SHA-256 verify the Cisco port-flap dataset
make replay-cisco   # stream it through Kafka into TimescaleDB
make eda            # regenerate docs/results/m2-cisco-portflap-eda.md
make bench-spark    # run the Spark feature job on it (stack up) -> docs/results/m3-*
make train          # compare detectors, log to MLflow, register the model -> docs/results/m5-*
make optical        # fetch the optical failure datasets and run the M6 study -> docs/results/m6-*
```

### gNMI and configuration security

```bash
make up-gnmi            # the stack with gNMI lab devices instead of the simulator, plus
                        # the collector and the config security service
docker compose --profile gnmi run --rm security python -m infraguard.security approve --all --by <name>
curl -H 'X-API-Key: ig_local_dev-only-key' 'localhost:8000/api/v1/security/findings'
curl -H 'X-API-Key: ig_local_dev-only-key' 'localhost:8000/api/v1/devices/leaf-01/config'
make lab-gnmi           # measure the collector against 20 local lab devices
```

With [Containerlab](https://containerlab.dev) installed, `lab/infraguard.clab.yml` runs three
Nokia SR Linux nodes; the `gNMI lab` GitHub Actions workflow deploys it and runs the collector
against them ([ADR-016](docs/adr/016-gnmi-collector.md),
[ADR-017](docs/adr/017-config-snapshots-and-findings.md)).

### Kubernetes

```bash
kind create cluster --name infraguard
docker build -f deploy/docker/Dockerfile -t infraguard:ci . && kind load docker-image infraguard:ci --name infraguard
deploy/k8s/overlays/kind/make-secrets.sh   # random passwords, an API key, a private CA
uv run python benchmarks/k8s_checks.py     # apply the overlay and run the checks below
```

`deploy/k8s/base` holds every service as plain YAML (Kustomize); the `kind` overlay adds the
namespace, generated secrets and the simulator. Every pod runs non-root with a read-only
filesystem under Pod Security `restricted`; NetworkPolicies let only labelled clients reach
TimescaleDB and Kafka; the API runs 2 replicas behind a disruption budget
([ADR-018](docs/adr/018-kubernetes-kustomize-kind.md)). The `Kubernetes (kind)` workflow
deploys it on every change and checks each of those promises from inside the cluster. Images
are scanned with Trivy on every push and published to GitHub Container Registry with an
SBOM and provenance from `main`. Authentication and its trade-offs:
[ADR-019](docs/adr/019-api-keys-and-kafka-auth.md); risks still open:
[threat model](docs/threat-model.md).

### Incidents and workflows

```bash
make bench-correlation   # scripted fault scenarios -> docs/results/m7-correlation.md
make up-workflows        # the stack plus a Temporal dev server (UI: http://localhost:8233) and worker
curl -H 'X-API-Key: ig_local_dev-only-key' 'localhost:8000/api/v1/incidents?state=open'
docker compose run --rm worker python -m infraguard.workflows approve <incident_id> --by <name>
```

Every open incident gets one response workflow. It waits for a person: no approval within
4 hours means escalation, and the fix is a dry run until M8 adds config access
([ADR-015](docs/adr/015-temporal-incident-workflows.md)).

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
| M5 | Detection baseline and ML with MLflow | done |
| M6 | Optical degradation study | done |
| M7 | Topology incident correlation, incident workflows on Temporal | done |
| M8 | gNMI collection (Containerlab) and config security | in review |
| M9 | Kubernetes, security hardening, CI/CD | in review |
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
deploy/           Dockerfiles, Kustomize manifests (k8s/), the Kafka broker scripts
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
