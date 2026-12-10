# ADR-020: Prove reliability with scripted failure experiments; keep AWS as validated code only

- Status: accepted
- Date: 2026-12-10
- Milestone: M10

## Context
Earlier milestones claimed that ingest is safe to crash and restart (ADR-003), that Spark resumes
from its checkpoint (ADR-006) and that producers survive a broker outage. Those claims were
argued from the design and covered by unit and integration tests, but never shown under real
failures with real processes. The plan also had an optional AWS deployment, which would add an
ongoing cloud bill to a portfolio project.

## Options considered
1. **Chaos tooling on Kubernetes (Chaos Mesh, Litmus):** realistic, but needs a working cluster
   for every run; kind cannot run in the development sandbox and adds minutes of setup per
   experiment.
2. **A Python harness that starts real containers and processes and breaks them** (Docker SDK
   to kill or stop Kafka and TimescaleDB, `SIGKILL` to process groups for ingest and Spark):
   runs anywhere Docker runs, including a GitHub runner, and checks exact invariants
   (acknowledged = stored, zero duplicates, identical Spark output).
3. **Deploy to AWS (EKS + MSK) and test there:** closest to production, but costs money every
   hour it exists and needs an approved budget.

## Decision
Option 2. `benchmarks/chaos.py` runs four experiments and `benchmarks/load_test.py` runs a
sustained load test; both fail on a broken invariant and run in the `Reliability` workflow.
AWS is written as Terraform (`deploy/terraform/aws`) and checked with `fmt` and `validate` in CI,
but not applied, by the project owner's decision (no cloud spend).

## Consequences
- Reliability claims in the README point at a reproducible run, not at the design.
- The harness tests one broker and one database, so it shows recovery, not failover. Replicated
  Kafka and database failover are not demonstrated.
- The Terraform can drift from what AWS accepts at apply time; `validate` checks the schema, not
  quotas, IAM propagation or cost.

## How we would know this was wrong
A failure seen in a real deployment that the harness could not reproduce (for example a
network partition rather than a crash), or a need to show multi-broker behaviour, which would
justify Chaos Mesh on a multi-node cluster or an approved, budget-capped AWS run.
