# ADR-005: One Python package with per-service entry points

- Status: accepted
- Date: 2026-12-02
- Milestone: M0

## Context
InfraGuard has several processes (simulator, ingest consumer, API, later Spark jobs and
collectors). They share the event schema, settings and client code. We are one developer.

## Options considered
1. **One repo, one package (`src/infraguard`), a subpackage per service.** Shared code is
   imported, not copied; one lockfile; one CI pipeline. Services still ship as separate
   container images with different entry points.
2. **One repo, several packages (uv workspace).** Cleaner dependency boundaries per service,
   but more configuration and slower iteration for a single developer.
3. **One repo per service.** Realistic for large teams, but schema changes need coordinated
   releases across repos, which is overhead with no benefit at this size.

## Decision
Option 1. The `src/` layout ensures tests run against the installed package rather than the
working directory. Heavy, service-specific dependencies (PySpark, MLflow) go in optional
dependency groups so the API image does not carry them.

## Consequences
- Easy refactoring across services; one place to evolve the schema.
- Discipline needed: services must only talk through Kafka, the database or HTTP, never by
  importing each other's internals. `common/` and `schemas/` are the only shared modules.

## How we would know this was wrong
Image sizes or CI times grow because of unrelated dependencies, or a second contributor needs
to release a service independently. Then move to a uv workspace (option 2).
