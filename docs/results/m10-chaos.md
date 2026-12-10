# M10 failure experiments

Run 2026-12-10 19:31 UTC, GitHub run 48626649694, 2 vCPUs, x86_64. Kafka 3.9.1 (TLS + SCRAM + ACLs), TimescaleDB 2.17.2, simulator events (88 per 10 s step, 10 devices).

Produced by `benchmarks/chaos.py` (`make chaos`) in the `Reliability` workflow. Each experiment
starts a fresh broker and database in Docker, runs the real services as processes, publishes
10,560 simulator events at a fixed rate, injects one fault and then checks exact invariants:
every event Kafka acknowledged is stored, and no `event_id` is stored twice. The script exits
non-zero if any check fails, which fails the workflow.

## Kafka broker killed: pass

Fault: `docker kill` the only broker, restart after 20 s.

| Check | Result | Detail |
|---|---|---|
| Kafka acknowledged every event | pass | 10,560 of 10,560 acknowledged, 0 failed |
| No event lost | pass | 10,560 rows stored for 10,560 events |
| No duplicate row | pass | 0 duplicates |

| Measure | Value |
|---|---|
| Broker down (kill to 'Kafka Server started') | 39.5 s |
| Broker back to every event produced so far stored | 1.6 s |
| Largest backlog (acknowledged, not yet stored) | 4,050 events |
| Ingest process restarts | 0 |

## Database down: pass

Fault: stop TimescaleDB (clean shutdown), start it after 20 s.

| Check | Result | Detail |
|---|---|---|
| Kafka acknowledged every event | pass | 10,560 of 10,560 acknowledged, 0 failed |
| No event lost | pass | 10,560 rows stored for 10,560 events |
| No duplicate row | pass | 0 duplicates |

| Measure | Value |
|---|---|
| Database unavailable | 21.8 s |
| Database back to every event produced so far stored | 0.5 s |
| Largest backlog (acknowledged, not yet stored) | 1,673 events |
| Ingest process restarts (crash on lost connection, then retry) | 15 |

## Consumers killed mid-stream: pass

Fault: `SIGKILL` one of 2 ingest processes 10 times at random points (2-6 s apart).

| Check | Result | Detail |
|---|---|---|
| Kafka acknowledged every event | pass | 10,560 of 10,560 acknowledged, 0 failed |
| No event lost | pass | 10,560 rows stored for 10,560 events |
| No duplicate row | pass | 0 duplicates |

| Measure | Value |
|---|---|
| Kills | 10 |
| Process restarts | 10 |
| Producer finished to all rows stored | 21.8 s |

## Spark job killed: pass

Fault: `SIGKILL` the Spark feature job after its first batch, restart on the same checkpoint.

| Check | Result | Detail |
|---|---|---|
| Same feature rows as the undisturbed run | pass | 5,280 vs 5,280; 0 missing, 0 different |

| Measure | Value |
|---|---|
| Feature rows, undisturbed run | 5,280 |
| Kill to new features written (restart incl. JVM start) | 29 s |
| Feature rows written before the kill | 1,680 |


## Reading the numbers

- **Broker down 39.5 s for a 20 s outage:** the container is restarted after 20 s; the rest is
  the broker's own startup (JVM, log recovery, KRaft controller). Ingest did not crash: the
  Kafka client retries until the broker is back.
- **Database outage, 15 ingest restarts:** ingest exits when its insert fails and is restarted
  1 s later; until the database answers, each restart fails fast. Offsets were never committed
  for the failed batches, so they were read again: no loss, and the `event_id` check prevented
  duplicates.
- **Consumers killed:** some kills land between the database write and the offset commit; the
  re-read batch is skipped by the `event_id` check, which is why duplicates stay at 0.
- **Spark:** the restarted job replays from its checkpoint and its final feature rows match an
  uninterrupted run exactly. 29 s is mostly JVM and Spark session start on 2 vCPUs.

## Local run for comparison (4 vCPUs, 2026-12-10)

Same checks, all passed: broker down 37.3 s, recovery 2.1 s, largest backlog 1,341; database
unavailable 21.7 s, recovery 0.5 s, 15 restarts; 10 consumer kills, all rows stored 21.7 s
after the producer finished; Spark kill to new features 18 s, 5,280 of 5,280 rows identical.

## Not covered

One broker and one database: these experiments show recovery after a crash, not failover to a
replica. Network partitions and slow (rather than dead) dependencies are not injected.
