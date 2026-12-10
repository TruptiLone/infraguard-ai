# InfraGuard AI

**Telemetry, anomaly detection and configuration security for network hardware fleets.**

[![CI](https://github.com/TruptiLone/infraguard-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/TruptiLone/infraguard-ai/actions/workflows/ci.yml)
[![Kubernetes (kind)](https://github.com/TruptiLone/infraguard-ai/actions/workflows/k8s.yml/badge.svg)](https://github.com/TruptiLone/infraguard-ai/actions/workflows/k8s.yml)
[![Reliability](https://github.com/TruptiLone/infraguard-ai/actions/workflows/reliability.yml/badge.svg)](https://github.com/TruptiLone/infraguard-ai/actions/workflows/reliability.yml)
[![gNMI lab](https://github.com/TruptiLone/infraguard-ai/actions/workflows/lab.yml/badge.svg)](https://github.com/TruptiLone/infraguard-ai/actions/workflows/lab.yml)

InfraGuard collects streaming telemetry from switches, routers and optical transponders,
stores it as time series, judges every device's health in near real time, detects
degradation, groups related alerts into incidents using the network topology, and checks
every device's running configuration against an approved baseline and a security policy.
Operators use it through a REST API and Grafana dashboards; incident response runs as
durable, human-approved workflows, and a crew of read-only AI agents investigates incidents
and security findings and proposes one fix for a person to approve.

It is built to production engineering standards: versioned event schemas, idempotent
at-least-once processing, authenticated and least-privilege messaging, Kubernetes manifests
tested on a real cluster in CI, scripted failure experiments, runbooks, and benchmarks that
report only measured numbers.

---

## Contents

- [Why this exists](#why-this-exists)
- [What it does](#what-it-does)
- [Results at a glance](#results-at-a-glance)
- [Architecture](#architecture)
- [Technical components](#technical-components)
- [Benchmarks](#benchmarks)
- [Reliability](#reliability)
- [AgenticOps](#agenticops)
- [Testing and CI](#testing-and-ci)
- [Kubernetes](#kubernetes)
- [Security](#security)
- [Getting started](#getting-started)
- [Milestones](#milestones)
- [Repository layout](#repository-layout)
- [Honesty policy](#honesty-policy)

## Why this exists

A data-centre or service-provider network is thousands of devices, each exposing hundreds of
counters and state fields (interface errors, optical power, CPU, BGP sessions). Three problems
keep recurring for the teams that run that hardware:

1. **Faults are found late.** Polling every few minutes, and relying on the device's own
   smoothed rate fields, means an outage or a degrading optic is seen long after it starts.
2. **One fault becomes a hundred alerts.** A failed spine link raises alarms on every device
   it touches; operators spend the first minutes of an incident working out which alarms
   belong together and which device is the cause.
3. **Configuration drifts.** Out-of-band changes and weak settings (plaintext management,
   default credentials) go unnoticed until they cause an outage or an audit finding.

InfraGuard addresses each with streaming telemetry (gNMI), detection evaluated against
labelled public data, topology-aware correlation, and continuous configuration checks, on a
platform that keeps working when its own parts fail.

## What it does

| Capability | How |
|---|---|
| **Collect** | gNMI Subscribe from devices (tested against Nokia SR Linux in Containerlab), a fleet simulator, and replay of a public Cisco IOS-XR dataset, all into Kafka with a versioned JSON schema |
| **Store** | Idempotent ingest into TimescaleDB hypertables; invalid events go to a dead-letter topic with a reason |
| **Compute features** | Spark Structured Streaming with event-time watermarks: counter-derived rates, EWMA, z-scores, one-minute rollups, Parquet archive |
| **Judge health** | A per-device state machine (healthy, degraded, fault detected, unknown) evaluated every 10 s, with hysteresis so a flapping signal does not flap the state |
| **Detect** | Rule, statistical and Isolation Forest detectors compared under one leakage-free protocol, tracked in MLflow, batch-scored in Spark with a rule fallback |
| **Correlate** | Alerts grouped into incidents by shared inventory links in a leaf-spine topology, with a ranked root-cause device |
| **Respond** | One Temporal workflow per incident: gather evidence, propose a fix, wait for human approval, apply (dry run), verify, escalate after 4 h |
| **Secure config** | Periodic config snapshots over gNMI Get, diffs against an approved baseline, and policy findings by severity |
| **Investigate (AgenticOps)** | Four specialist agents (telemetry, root cause, config/security, fix) read the API with a read-only key; code checks their proposal; a person approves; every step goes into a hash-chained audit log. New high-severity config findings start an investigation on their own, and an approved restore produces the exact list of paths to put back (dry run) |
| **Serve** | Authenticated REST API (FastAPI), Grafana NOC and platform dashboards, Prometheus metrics and alert rules |

## Results at a glance

Every number below was measured in this repository; each links to the run or document that
produced it, with machine, workload and date. The full log of findings and the decisions they
led to is in [docs/OBSERVATIONS.md](docs/OBSERVATIONS.md).

| Area | Result | Evidence |
|---|---|---|
| Detection speed | A port outage showed in **10 s** using rates computed from byte counters, versus **71 s** using the router's own rate field | [M2 EDA](docs/results/m2-cisco-portflap-eda.md) |
| Detection quality | The interface state rule caught **6 of 6** labelled link events with **0** false alarms; an Isolation Forest caught 2, with 93 of its 95 alarms on management ports, so the rule stays the alert | [M5 detection](docs/results/m5-detection-cisco.md) |
| Alert noise | Grouping by shared inventory link hid **3.9%** of real faults inside other incidents, versus **36.8%** for a 1-hop radius, and named the right root device in **1,153 of 1,153** cases | [M7 correlation](docs/results/m7-correlation.md) |
| Real devices | gNMI streamed from **3 of 3** SR Linux nodes, recovered **6.0 s** after a gNMI server restart, and an out-of-band change produced exactly **1** config diff | [M8 gNMI](docs/results/m8-gnmi-collector.md) |
| Ingest throughput | Bulk `COPY` per batch stored **16,405 events/s** on one worker, **5.0x** the per-row INSERT path | [ingest throughput](docs/results/ingest-cisco-copy.md) |
| Data safety under failure | Broker kill, database outage, 10 random consumer kills and a Spark kill: **every acknowledged event stored exactly once**, Spark output identical to an uninterrupted run | [M10 failure experiments](docs/results/m10-chaos.md) |
| Sustained load | **3,600,000 of 3,600,000** events stored at 2,000 events/s for 30 minutes on a 2-vCPU runner; backlog p99 **0.51 s**; API p99 **6.8 ms** over 8,864 requests, 0 errors | [M10 load test](docs/results/m10-load-test.md) |
| Zero-downtime rollout | Replacing both API pods on Kubernetes under steady load answered **1,641 of 1,641** requests | [M9 Kubernetes](docs/results/m9-kubernetes.md) |

Two findings changed the design rather than confirming it: replaying the dataset in file order
made the stream job drop **55%** of rows as late (the file is grouped by sensor path, not
time), and the optical transponder reports a bit-error rate of **0** during loss of signal, so
a "BER too high" alarm missed all 131 hard failures in the optical study.

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    DEV[Network devices<br/>SR Linux / lab]
    SIM[Simulator /<br/>dataset replay]
  end
  DEV -- gNMI Subscribe --> GNMI[gNMI collector]
  DEV -- gNMI Get --> SEC[Config security]
  GNMI --> K[(Kafka<br/>TLS + SCRAM)]
  SIM --> K
  K --> ING[Ingest]
  K --> SP[Spark Structured<br/>Streaming]
  ING --> DB[(TimescaleDB)]
  SP --> DB
  SP --> PQ[(Parquet archive)]
  PQ --> SC[Spark batch scoring]
  MLF[(MLflow registry)] --> SC
  SC --> DB
  SEC --> DB
  DB --> HL[Health state machine]
  HL --> DB
  DB --> COR[Topology correlation]
  COR --> DB
  COR -- new incident --> TMP[Temporal incident<br/>workflows]
  SEC -- new high finding --> TMP
  TMP --> DB
  TMP --> AG[Agent crew<br/>read-only]
  AG -- GET + read key --> API
  DB --> API[REST API<br/>FastAPI]
  DB --> G[Grafana]
  P[Prometheus] --> G
```

Every service exposes Prometheus metrics (not drawn). Data flows one way through Kafka, so a
slow or failed consumer never blocks producers, and every stage after Kafka can be restarted
and replayed without duplicating data (deterministic event IDs and idempotent writes,
[ADR-003](docs/adr/003-idempotency-not-exactly-once.md)).

## Technical components

| Layer | Technology | Role | Decision |
|---|---|---|---|
| Language and tooling | Python 3.12, uv, ruff, mypy (strict), pytest | One package with a subpackage per service; locked dependencies | [ADR-005](docs/adr/005-python-monorepo.md) |
| Messaging | Apache Kafka 3.9 (KRaft) | Durable buffer between producers and consumers; replay | [ADR-001](docs/adr/001-kafka-between-services.md) |
| Schema | Versioned JSON Schema | Validates every event; invalid ones to a dead-letter topic | [ADR-004](docs/adr/004-json-schema-versioning.md) |
| Storage | TimescaleDB 2.17 (PostgreSQL) | Time-series hypertables, rollups, incidents, config snapshots | [ADR-002](docs/adr/002-timescaledb.md) |
| Stream processing | Apache Spark Structured Streaming | Stateful per-series features with watermarks; Parquet archive | [ADR-006](docs/adr/006-spark-for-stateful-features.md), [ADR-007](docs/adr/007-event-time-watermarks-and-counters.md), [ADR-008](docs/adr/008-parquet-raw-archive.md) |
| Health | Python service, state machine | Device health every 10 s with hysteresis | [ADR-009](docs/adr/009-device-health-state-machine.md) |
| Detection and ML | scikit-learn, MLflow, Spark batch scoring | Detector comparison, model registry, rule fallback | [ADR-011](docs/adr/011-detection-baseline-and-evaluation.md), [ADR-012](docs/adr/012-batch-scoring-in-spark-with-rule-fallback.md) |
| Correlation | NetworkX over the inventory topology | Alerts into incidents, root-cause ranking | [ADR-014](docs/adr/014-topology-incident-correlation.md) |
| Workflows | Temporal | Durable, human-approved incident response | [ADR-015](docs/adr/015-temporal-incident-workflows.md) |
| Device telemetry | gNMI (gRPC), Containerlab, Nokia SR Linux | Streaming collection and config snapshots | [ADR-016](docs/adr/016-gnmi-collector.md), [ADR-017](docs/adr/017-config-snapshots-and-findings.md) |
| API | FastAPI, psycopg 3 pool | Authenticated read API with OpenAPI docs; one write route (decisions on agent proposals) | [ADR-019](docs/adr/019-api-keys-and-kafka-auth.md) |
| Agents | Claude (Messages API, tool use), our own loop as Temporal activities | Four specialists, code-enforced guardrails, hash-chained audit, rule fallback | [ADR-021](docs/adr/021-agent-crew-on-temporal.md), [ADR-022](docs/adr/022-agent-guardrails-and-audit.md), [ADR-023](docs/adr/023-self-defending-configuration.md) |
| Observability | Prometheus, Grafana (dashboards as code) | Pipeline and fleet metrics, 6 alert rules | [ADR-010](docs/adr/010-prometheus-grafana-observability.md) |
| Deployment | Docker, Kustomize, kind, GHCR | Same manifests locally and in CI; images published with SBOM and provenance | [ADR-018](docs/adr/018-kubernetes-kustomize-kind.md) |
| Cloud (validated only) | Terraform: EKS, MSK, KMS, Budgets | AWS design checked in CI, never applied | [ADR-020](docs/adr/020-reliability-testing-and-no-cloud-apply.md) |

## Benchmarks

All numbers are measured; the linked document gives the machine, workload, date and the
command that reproduces it.

| Benchmark | Workload | Result | Source |
|---|---|---|---|
| Ingest throughput, one worker | 8.0 M Cisco IOS-XR events, 4 vCPUs | 16,405 events/s (COPY); 3,282 events/s (per-row INSERT) | [ingest-cisco-copy](docs/results/ingest-cisco-copy.md) |
| Sustained load, 2 ingest workers + API | 2,000 events/s for 30 min, 10 devices, API at 5 requests/s, 2 vCPUs | 3.6 M of 3.6 M stored, 0 duplicates; backlog p99 1,019 events (0.51 s); API p50 / p99 2.7 / 6.8 ms; 0 restarts | [m10-load-test](docs/results/m10-load-test.md) |
| Spark feature job | Cisco dataset, event-time order | 0% of rows dropped as late (55% in file order) | [m3-spark-features-cisco](docs/results/m3-spark-features-cisco.md) |
| Health evaluation | Cisco replay, 8.0 M rows, 15 devices | 329 ms median, 461 ms p99 per fleet evaluation; 5 of 6 labelled events detected | [m4-health-cisco](docs/results/m4-health-cisco.md) |
| Detector comparison | Labelled link events, time split | state rule 6/6, 0 false alarms | [m5-detection-cisco](docs/results/m5-detection-cisco.md) |
| Optical failure detection | Public optical testbed | receiver alarms 3-6 s after onset, no early warning | [m6-optical-failure](docs/results/m6-optical-failure.md) |
| Incident correlation | Scripted faults, 10/h, leaf-spine | 3.9% hidden faults, 1,153/1,153 root devices | [m7-correlation](docs/results/m7-correlation.md) |
| gNMI collector | 20 lab devices x 32 interfaces; 3 SR Linux nodes in CI | 3,226 events/s at 9% of one core; 6.0 s back after a server restart | [m8-gnmi-collector](docs/results/m8-gnmi-collector.md) |
| Kubernetes deploy and rollout | kind, 2 vCPUs | 83 s to data through the API; 1,641/1,641 requests during API rollout, p99 21.1 ms | [m9-kubernetes](docs/results/m9-kubernetes.md) |

## Reliability

`benchmarks/chaos.py` starts the real broker, database and services and breaks them on
purpose; it fails if any acknowledged event is lost or stored twice. It runs in the
`Reliability` workflow on every change to the harness ([ADR-020](docs/adr/020-reliability-testing-and-no-cloud-apply.md)).

| Experiment (GitHub runner, 2 vCPUs) | Fault | Events acknowledged / stored / duplicated | Recovery |
|---|---|---|---|
| Kafka broker killed | `docker kill`, restarted after 20 s | 10,560 / 10,560 / 0 | all events stored 1.6 s after the broker was back; ingest did not crash |
| Database down | TimescaleDB stopped for 20 s | 10,560 / 10,560 / 0 | all events stored 0.5 s after the database was back |
| Ingest consumers killed | `SIGKILL` 10 times at random moments | 10,560 / 10,560 / 0 | 10 kills, 10 automatic restarts |
| Spark job killed | `SIGKILL` mid-stream, restart from checkpoint | 5,280 feature rows, identical to an undisturbed run | new features 29 s after the kill |

Full results: [m10-chaos.md](docs/results/m10-chaos.md). The 30-minute load test is in
[m10-load-test.md](docs/results/m10-load-test.md).

Each failure mode has a runbook (how you notice, what recovers on its own, what to check, how
to fix and confirm): [docs/runbooks](docs/runbooks/README.md).

## AgenticOps

A new incident (opt-in: `INFRAGUARD_INCIDENT_RESPONDER=agents`) or a newly opened
high-severity configuration finding starts an `AgentInvestigationWorkflow` in Temporal:

1. **Gather**: code reads the incident or finding (no model involved).
2. **Investigate**: the telemetry analyst, root-cause investigator and config/security checker
   run in parallel, each with only the read tools its job needs, a turn, tool-call and token
   budget, and a strict report schema.
3. **Propose**: the fix proposer picks one action from a fixed catalogue.
4. **Check**: code rejects anything not in the catalogue, any device no evidence showed, a
   restore without a reported change, a drain of a device that is not the root, or a change
   without a rollback. A rejected proposal becomes `investigate`, with the reasons.
5. **Approve**: a person decides (`POST /api/v1/agent-runs/{id}/decision` with a key that
   has the `write` scope, or the CLI). No answer in 4 hours escalates; nothing defaults to yes.
6. **Act and verify**: runbook actions are handed to a person; `restore_baseline` records
   the exact restore plan as a dry run (no device writes yet, [ADR-023](docs/adr/023-self-defending-configuration.md)).

Without an `ANTHROPIC_API_KEY` the same workflow runs and falls back to the M7 rules. Tests
replay scripted responses in the Messages API format, so CI needs no key and spends nothing.
No live-model accuracy numbers are published yet: that evaluation needs an approved API budget.

## Testing and CI

**267 automated tests** (222 unit, 45 integration), plus lint
(ruff), strict type checking (mypy) and pre-commit hooks.

| Level | What it covers | Where |
|---|---|---|
| Unit | Schemas, validation, feature maths, health state machine, detectors, correlation, gNMI mapping, API auth, config policy, restore plans, agent loop and guardrails (scripted model), manifests, dashboards | `tests/unit` |
| Integration | Real Kafka and TimescaleDB in containers (Testcontainers): end-to-end ingest, crash between write and commit, Kafka TLS + SCRAM + ACL refusals, Spark features and scoring, health, correlation, API, Temporal incident and agent workflows (time-skipping test server), self-defending config end to end with lab gNMI devices | `tests/integration` |
| Real devices | gNMI collector and config security against 3 Nokia SR Linux nodes in Containerlab | `gNMI lab` workflow |
| Cluster | Deploy to kind; NetworkPolicy, Pod Security, PDB and zero-downtime rollout checks from inside the cluster | `Kubernetes (kind)` workflow |
| Failure and load | Broker, database, consumer and Spark failures; 30-minute sustained load | `Reliability` workflow |
| Supply chain | Trivy scans of images and manifests (fail on fixable HIGH/CRITICAL), SBOM and provenance on release | `CI`, `Release images` |

| Workflow | Trigger | Jobs |
|---|---|---|
| `CI` | every push | lint, type check, unit tests with coverage; integration tests; image build and Trivy scan; manifest validation; Terraform `fmt` + `validate` |
| `Kubernetes (kind)` | changes to code or manifests | build images, deploy, run `benchmarks/k8s_checks.py` |
| `gNMI lab` | changes to collector or lab | Containerlab with SR Linux, collector and security checks |
| `Reliability` | changes to the harness, or manual | failure experiments, load test |
| `Release images` | push to `main` | publish images to GHCR with SBOM and provenance |

## Kubernetes

Plain YAML in `deploy/k8s/base`, composed with Kustomize; the `kind` overlay adds the
namespace, generated secrets and the simulator ([ADR-018](docs/adr/018-kubernetes-kustomize-kind.md)).

| Component | Kind | Notes |
|---|---|---|
| TimescaleDB | StatefulSet + PVC + Service | the only workload with persistent data |
| Kafka (KRaft, single node) | StatefulSet + PVC + Service | TLS + SCRAM listener for clients; plaintext only on loopback inside the pod |
| `migrate` | Job | schema migrations (Alembic), idempotent |
| `kafka-init` | Job | topics and per-service ACLs, idempotent |
| API | Deployment (2 replicas) + Service + PodDisruptionBudget | spread across nodes; readiness checks the schema version |
| Ingest | Deployment (2 replicas) + PodDisruptionBudget | one Kafka consumer group; liveness via a heartbeat file |
| Health, correlation | Deployments | one replica each (a single writer per table) |
| NetworkPolicies | 5 | default-deny ingress; only pods labelled as DB or Kafka clients reach TimescaleDB and Kafka; API and metrics ports opened explicitly |
| ServiceAccount | 1 | no API token mounted |
| Config | 2 ConfigMaps, Secrets generated per cluster | no secret in the repository |

Every pod runs as non-root with a read-only root filesystem, all Linux capabilities dropped and
the `RuntimeDefault` seccomp profile; the namespace enforces Pod Security `restricted`. The
`Kubernetes (kind)` workflow deploys the overlay on every relevant change and checks each of
these promises from inside the cluster ([results](docs/results/m9-kubernetes.md)). An AWS
version of the platform (EKS, MSK with SCRAM, KMS, budget alerts) is written as Terraform in
[deploy/terraform/aws](deploy/terraform/aws/README.md) and validated in CI, but not applied.

## Security

- **API:** every `/api/v1` request needs an API key with the right scope; keys are stored only
  as SHA-256 hashes; refusals are counted by reason.
- **Kafka:** TLS only, SCRAM-SHA-512, one user per service with least-privilege ACLs (the
  ingest service cannot write the topic it reads). Tested refusals in
  [M9 results](docs/results/m9-kubernetes.md#kafka-authentication-and-acls-integration-test-local-docker).
- **Images:** minimal base, packages upgraded at build, Trivy-scanned, SBOM and provenance.
- **Configuration security:** device configs checked against a baseline and policy.
- **Agents:** read-only API key and GET-only client; tool allowlists per role; proposals
  checked by code against an action catalogue and the evidence; human approval by an
  authenticated key; append-only, hash-chained audit log enforced by database triggers.
- Open risks and mitigations: [threat model](docs/threat-model.md).

## Getting started

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker.

```bash
make install            # pinned dependencies + pre-commit hooks
make check              # lint, type check, unit tests
make test-integration   # real Kafka + TimescaleDB in containers
make up && make demo    # dev certificates, the stack, live telemetry through the API
make down
```

While the stack runs: API docs at http://localhost:8000/docs, Grafana at
http://localhost:3000 (NOC and platform dashboards), Prometheus at http://localhost:9090.
The local stack accepts the API key `ig_local_dev-only-key`; create your own with
`uv run python -m infraguard.api new-key --name you` and add the printed entry to
`INFRAGUARD_API_KEYS`.

<details>
<summary><b>More: real data, gNMI, incidents, agents, Kubernetes, reliability</b></summary>

### Real data

```bash
make data           # fetch + SHA-256 verify the Cisco port-flap dataset
make replay-cisco   # stream it through Kafka into TimescaleDB
make eda            # regenerate docs/results/m2-cisco-portflap-eda.md
make bench-spark    # Spark feature job on it (stack up) -> docs/results/m3-*
make train          # compare detectors, log to MLflow, register the model -> docs/results/m5-*
make optical        # fetch the optical datasets and run the M6 study -> docs/results/m6-*
```

### gNMI and configuration security

```bash
make up-gnmi            # lab gNMI devices instead of the simulator, plus collector and security
docker compose --profile gnmi run --rm security python -m infraguard.security approve --all --by <name>
curl -H 'X-API-Key: ig_local_dev-only-key' 'localhost:8000/api/v1/security/findings'
make lab-gnmi           # measure the collector against 20 local lab devices
```

With [Containerlab](https://containerlab.dev) installed, `lab/infraguard.clab.yml` runs three
Nokia SR Linux nodes.

### Incidents and workflows

```bash
make bench-correlation   # scripted fault scenarios -> docs/results/m7-correlation.md
make up-workflows        # the stack plus Temporal (UI: http://localhost:8233) and a worker
curl -H 'X-API-Key: ig_local_dev-only-key' 'localhost:8000/api/v1/incidents?state=open'
docker compose run --rm worker python -m infraguard.workflows approve <incident_id> --by <name>
```

### AgenticOps

```bash
make test-agents         # agent loop, guardrails, restore plans (no API key needed)
# Optional, costs API usage: export ANTHROPIC_API_KEY=...  (without it: rule fallback)
INFRAGUARD_INCIDENT_RESPONDER=agents make up-workflows
docker compose run --rm worker python -m infraguard.workflows investigate incident <incident_id>
curl -H 'X-API-Key: ig_local_dev-only-key' localhost:8000/api/v1/agent-runs/agent-incident-<incident_id>/audit
curl -X POST -H 'X-API-Key: ig_approver_dev-only-key' -H 'Content-Type: application/json' \
  -d '{"approved": true, "note": "checked the reports"}' \
  localhost:8000/api/v1/agent-runs/agent-incident-<incident_id>/decision
```

### Kubernetes (kind)

```bash
kind create cluster --name infraguard
docker build -f deploy/docker/Dockerfile -t infraguard:ci . && kind load docker-image infraguard:ci --name infraguard
deploy/k8s/overlays/kind/make-secrets.sh   # random passwords, an API key, a private CA
uv run python benchmarks/k8s_checks.py     # apply the overlay and run the checks
```

### Reliability

```bash
make chaos                   # four failure experiments (~15 min)
make load-test MINUTES=5     # sustained load (default 30 min at 2,000 events/s)
```

</details>

## Milestones

| # | Milestone | Status |
|---|---|---|
| M0 | Repository foundation: tooling, CI, ADRs | done |
| M1 | Vertical slice: simulator, Kafka, TimescaleDB, API | done |
| M2 | Public Cisco telemetry ingestion and analysis | done |
| M3 | Spark Structured Streaming features | done |
| M4 | Device health state machine and observability | done |
| M5 | Detection baseline and ML with MLflow | done |
| M6 | Optical degradation study | done |
| M7 | Topology incident correlation, Temporal incident workflows | done |
| M8 | gNMI collection (Containerlab) and configuration security | done |
| M9 | Kubernetes, security hardening, CI/CD | done |
| M10 | Failure experiments, load test, runbooks, AWS design (validated, not applied) | done |
| M11 | AgenticOps: specialist agents over the API, human-approved fixes, self-defending config | in review |

Each milestone ends with tests, green CI, a results document and a learning note in
[docs/learning](docs/learning).

## Repository layout

```text
src/infraguard/     one package, a subpackage per service
tests/              unit and integration tests
benchmarks/         scripts that produce docs/results (throughput, chaos, load, cluster checks)
deploy/             Dockerfiles, Kustomize manifests (k8s/), Kafka broker scripts, Terraform
monitoring/         Prometheus config and alert rules, Grafana dashboards as code
lab/                Containerlab topology and gNMI targets
docs/adr/           architecture decision records (ADR-001 to ADR-023)
docs/results/       measured results, each with machine, workload and date
docs/runbooks/      one page per failure mode
docs/learning/      concept notes written per milestone
docs/OBSERVATIONS.md  dated log of findings and the decisions they led to
```

## Honesty policy

Every number in this repository is a measured result with the machine, workload and date next
to it, or is explicitly labelled as a target. Datasets are public and used under their
licenses: the Cisco telemetry dataset ([cisco-ie/telemetry](https://github.com/cisco-ie/telemetry),
CDLA-Permissive-1.0) is used without any implied affiliation with Cisco. The ARNO optical
failure dataset has no upstream license file, so it is downloaded for local analysis only and
never committed; only derived statistics are published, with attribution
([ADR-013](docs/adr/013-optical-dataset-use-and-lead-time-protocol.md)).

## License

MIT
