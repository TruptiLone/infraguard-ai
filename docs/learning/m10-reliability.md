# M10 learning note: failure experiments, load testing, runbooks and infrastructure as code

## What M10 adds
- `benchmarks/chaos.py`: four failure experiments against real containers and processes
  (Kafka broker kill, database outage, repeated ingest kills, Spark kill), each checked
  against exact invariants; `make chaos`.
- `benchmarks/load_test.py`: a sustained-load test (default 2,000 events/s for 30 minutes)
  with two ingest workers, health, correlation and API traffic; `make load-test`.
- The `Reliability` workflow runs both on a GitHub runner; results in
  [m10-chaos.md](../results/m10-chaos.md) and [m10-load-test.md](../results/m10-load-test.md).
- [Runbooks](../runbooks/README.md), one per failure mode.
- `deploy/terraform/aws`: EKS, MSK with SCRAM, KMS and a cost budget, validated in CI and never
  applied ([ADR-020](../adr/020-reliability-testing-and-no-cloud-apply.md)).

## Concepts to be able to explain
- **Chaos engineering.** Break the system on purpose, in a controlled way, to check a claim
  ("no event is lost if the broker dies") before a real outage checks it for you. A useful
  experiment states its *invariant* up front and fails loudly when it breaks.
- **Invariants over averages.** "Acknowledged = stored, duplicates = 0" is checkable exactly;
  "recovery looked fast" is not. Count, then compare.
- **At-least-once + idempotency = effectively once.** Kafka may deliver a message twice
  (consumer crashed after writing, before committing). Deterministic event IDs and
  `ON CONFLICT DO NOTHING` make the second write a no-op.
- **Producer acks and idempotence.** `acks=all` means the broker has the message before the
  producer counts it as sent; `enable.idempotence` stops a retry from creating a duplicate in
  the log. Only *acknowledged* events are promised; the experiment counts exactly those.
- **Consumer group rebalancing.** When a consumer dies, its partitions move to the survivors
  after the session timeout; uncommitted messages are read again by the new owner.
- **Checkpoints in stream processing.** Spark writes offsets and window state before
  committing a micro-batch's output, so after a crash it replays that batch. The output is
  only correct if the sink tolerates the replay (upserts or insert-if-absent).
- **Process groups.** Killing a Python parent does not kill the JVM it started. A real crash
  takes the whole group (`os.killpg`), which is what the experiment must imitate.
- **Backlog vs latency.** Backlog (acknowledged minus stored) is how far behind the pipeline
  is; divided by the input rate it is roughly the delay a new event sees.
- **Load test shape.** Warm-up (excluded), steady state (measured), drain (how long the backlog
  takes to clear after input stops). Report percentiles (p50/p99), not only averages.
- **Runbooks.** For each failure: how you notice, what recovers by itself, what to check, how
  to fix, how to confirm. Written before the incident, tested by the experiments.
- **Infrastructure as code without spending.** `terraform validate` checks the configuration
  against the provider's schema; it does not create anything or check quotas and prices.
  A budget resource and a refusal of `0.0.0.0/0` are guardrails written into the code.

## Questions to test yourself
1. During the database outage ingest restarted many times. Why is that safe, and why does it
   not cause duplicates?
2. Why does the broker-kill experiment count *acknowledged* events, not *sent* ones?
3. The consumer-kill experiment kills processes at random moments. Which moment is the most
   dangerous one for duplicates, and what makes it safe here?
4. Why would killing only the Python process have made the Spark experiment pass for the wrong
   reason?
5. What does a single-broker experiment not tell you about a three-broker production cluster?
6. The load test's backlog stays in the hundreds of events. What would you look at first if it
   started growing steadily?
7. Why is TimescaleDB still a StatefulSet in the AWS design instead of RDS?
8. What could still go wrong the first time someone runs `terraform apply` on this code?

## What we measured
On a 2-vCPU GitHub runner, 2026-12-10 ([chaos](../results/m10-chaos.md),
[load](../results/m10-load-test.md)):
- Broker killed for 20 s, database stopped for 20 s, ingest killed 10 times: in every case
  **10,560 of 10,560** acknowledged events stored and **0** duplicates.
- The database outage restarted ingest **15** times; the broker outage restarted it **0** times.
  Same guarantee, different mechanism: crash-and-retry vs client-side reconnect.
- Spark killed mid-stream and restarted from its checkpoint: **5,280 of 5,280** feature rows
  identical to an undisturbed run.
- 30 minutes at 2,000 events/s: **3,600,000 of 3,600,000** stored, backlog p99 **0.51 s** and
  not growing, API p99 **6.8 ms**, no restarts.
- A harness bug worth remembering: the first Spark experiment "recovered" in 0 s because
  killing the Python process left the JVM running. Killing the process group fixed the
  experiment, not the product.
