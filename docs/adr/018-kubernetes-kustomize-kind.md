# ADR-018: Kubernetes manifests with Kustomize, validated on kind in CI

- Status: accepted
- Date: 2026-12-03
- Milestone: M9

## Context
Docker Compose runs the whole stack on one laptop, but says nothing about how the services
behave where they would really run: several replicas, rolling updates, pods killed and
rescheduled, limits enforced, a network where any pod can reach any other. We want manifests
that show those practices, are checked on every change, and need no cloud account. Every
service already ships in one image with a per-service entry point (ADR-005).

## Options considered
1. **Helm chart.** The common packaging format, with values files and a release history.
   Its Go templates mix YAML and logic, the rendered output is what really matters, and the
   chart becomes a second program to test.
2. **Kustomize.** Plain YAML in a base, patched per environment by overlays; built into
   `kubectl` (`kubectl apply -k`). No templating language, so what you read is what is applied.
   No release history or rollback command of its own (`kubectl rollout undo` per Deployment).
3. **An operator per stateful service** (Strimzi for Kafka, CloudNativePG for PostgreSQL).
   The right answer for production state, but too much to run and explain for a portfolio
   cluster that lives for one CI job.

## Decision
Kustomize: `deploy/k8s/base` holds every workload, `deploy/k8s/overlays/kind` adds the
namespace (Pod Security `restricted`), generated secrets, the simulator and the CI image tag.
Kafka and TimescaleDB run as single-replica StatefulSets in the base, explicitly as stand-ins
for managed services or operators.

What every workload gets:
- **Probes.** API: startup and liveness on `/health/live`, readiness on `/health/ready`, which
  is only true once the database answers *and* is migrated to this code's schema. Workers:
  an exec liveness probe on a heartbeat file the main loop touches each cycle (their metrics
  thread would keep answering HTTP while the loop is stuck). A failing database does not stop
  the heartbeat, so liveness never restarts pods for an outage a restart cannot fix.
- **Order without scripts.** Migrations and Kafka topics/ACLs are idempotent Jobs; workers
  wait in an init container until the schema is at their version.
- **Requests and memory limits** on every container. No CPU limits: throttling a
  latency-sensitive Python process hurts more than it protects on a shared node.
- **Disruption.** The API runs 2 replicas, `maxUnavailable: 0`, a 5 s preStop pause and a PDB
  (`minAvailable: 1`); ingest runs 2 consumers with `maxUnavailable: 1`. Health and
  correlation are singletons with the `Recreate` strategy, so two copies never write state at
  once.
- **Security context.** Non-root, read-only root filesystem, no privilege escalation, all
  capabilities dropped, seccomp `RuntimeDefault`, no service-account token. The namespace
  enforces Pod Security `restricted`, so the API server rejects any pod that does not.
- **NetworkPolicies.** Default deny for ingress; TimescaleDB and Kafka only accept pods
  labelled as their clients; only the API is reachable from outside the namespace.

`.github/workflows/k8s.yml` creates a kind cluster on every change to deploy code, applies the
overlay and checks each promise from inside the cluster (`benchmarks/k8s_checks.py`).

## Consequences
- One image, many entry points: the manifests repeat the pod boilerplate per Deployment
  (Kustomize has no loops). Accepted: it is readable and each service's spec is complete.
- Kafka and TimescaleDB here are not highly available and are not what production would run.
  Swapping them for MSK/RDS or operators changes the overlay, not the services.
- Temporal (M7) and the gNMI services (M8) are not in the kind deployment yet.
- What is validated on kind: scheduling, probes, policies, security contexts, rollouts.
  What is not: multiple nodes and zones, real load balancers, storage classes, autoscaling.
  M10's short AWS run is where those get checked.

## How we would know this was wrong
Overlays that patch most of the base (a sign we needed templating after all), or a need to
roll back a whole release atomically, which Helm does and Kustomize does not.
