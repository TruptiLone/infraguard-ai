# M9 results: Kubernetes on kind, authentication, image scanning

All numbers are measured. Machine: GitHub-hosted `ubuntu-latest` runner, 2 vCPUs, 7.9 GB
RAM, one kind node (Kubernetes 1.32.2, kind 0.27.0). Workload: the `kind` overlay
(TimescaleDB, Kafka, migrate and kafka-init Jobs, API x2, ingest x2, health, correlation,
simulator for 10 devices). Produced by `benchmarks/k8s_checks.py` in the `Kubernetes (kind)`
workflow.

## Deployment checks (run 47033988659, 2026-12-03 04:21 UTC)

| Check | Result | Detail |
|---|---|---|
| Telemetry flows simulator -> Kafka (TLS + SCRAM) -> ingest -> DB -> API | pass | 10 of 10 devices readable |
| API refuses a missing key and a wrong key | pass | 401 and 401 |
| API answers a valid key | pass | 200 |
| NetworkPolicy: TimescaleDB only from pods labelled `infraguard.io/db-client` | pass | unlabelled pod: connection timed out; labelled: open |
| NetworkPolicy: Kafka only from pods labelled `infraguard.io/kafka-client` | pass | unlabelled pod: timed out; labelled: open |
| Pod Security `restricted` rejects a pod running as root | pass | API server: `violates PodSecurity "restricted:latest": runAsNonRoot != true` |
| PDB: second API eviction refused while the first is replaced | pass | evicted, then refused by the disruption budget |
| Rolling restart of the API under load drops no request | pass | 1,641 of 1,641 answered 200 |

| Measure | Value |
|---|---|
| `kubectl apply` to setup Jobs complete (migrate, kafka-init) | 71 s |
| `kubectl apply` to every Deployment available | 80 s |
| `kubectl apply` to all 10 simulated devices readable through the API | 83 s |
| API rolling restart (2 pods) | 11 s |
| Requests during the restart window (one client, every 50 ms, 90 s) | 1,641; p50 3.9 ms, p99 21.1 ms |
| Failed requests during the restart | 0 |
| Container restarts | migrate Job: 3 (database still starting); every other container: 0 |

The first run (47032883541, same commit minus the root-specific Pod Security check) gave
72 s / 72 s / 75 s, 1,661 of 1,661 requests answered during the restart, and the same 3
migrate retries.

## Kafka authentication and ACLs (integration test, local Docker)

`tests/integration/test_kafka_security.py` starts the broker with the same script as compose
and kind. Each role does its own job end to end (producer -> ingest -> TimescaleDB, the bad
event to the invalid topic), and is refused everything else:

| Attempt | Result |
|---|---|
| ingest writes `fleet.telemetry.raw` | `TOPIC_AUTHORIZATION_FAILED` |
| producer reads it, using ingest's consumer group | authorization error |
| spark writes it | `TOPIC_AUTHORIZATION_FAILED` |
| right user, wrong password | refused (authentication failed) |
| broker certificate from another CA | refused (TLS verification) |
| plaintext client | refused |

## Image scanning (CI `docker` job)

| Run | Finding (HIGH, fix available) | Where | Action |
|---|---|---|---|
| 47033988792 | none in Debian packages | `python:3.12-slim` (Debian 13.8) | a local scan of the same base tag had shown libzstd CVE-2026-124851; the Dockerfile now runs `apt-get upgrade` in the runtime stage |
| 47033988792 | CVE-2026-18140 in `aws-smithy-json` 0.62.3 | `temporalio/bridge/sdk-core/Cargo.lock` | the Rust source tree vendored in the temporalio wheel; the compiled bridge's own lock has no such crate (traced: only its S3 driver uses it). Removed the 13 MB source tree from the image instead of ignoring the finding |

Every Python package in the image scanned clean. The Spark image is scanned report-only.
