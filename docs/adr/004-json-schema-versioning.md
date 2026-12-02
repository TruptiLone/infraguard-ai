# ADR-004: JSON events validated by Pydantic, with an explicit schema_version

- Status: accepted
- Date: 2026-12-02
- Milestone: M1

## Context
Every service reads the same telemetry events. Schemas will evolve (new fields, new metric
types, new sources). We want strong validation now without operating extra infrastructure.

## Options considered
1. **JSON + Pydantic + `schema_version` field.** Human-readable, easy to debug with
   `kafka-console-consumer`, one shared model in Python. Larger messages than binary formats.
2. **Avro or Protobuf + Schema Registry.** Compact, compatibility checks enforced by the
   registry. One more service to run; tooling friction in early milestones.

## Decision
Option 1 for now. Rules: additive changes only within a version; consumers reject unknown
versions to the DLQ; producers never reuse a field name with a new meaning. Revisit when
message size or multi-language consumers matter (gNMI collectors may push us to Protobuf in
M8).

## Consequences
- Validation happens in the consumer; invalid data is routed to `fleet.events.invalid` with
  a reason header instead of being dropped.
- Compatibility is enforced by tests, not by a registry.

## How we would know this was wrong
Kafka throughput benchmarks in M4/M10 show serialization or message size as the bottleneck,
or a non-Python service needs the schema.
