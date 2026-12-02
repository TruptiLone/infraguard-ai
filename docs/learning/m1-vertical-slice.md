# M1 learning note: the first vertical slice

## What the slice does
```
simulator --(JSON, key=device_id)--> Kafka fleet.telemetry.raw
   --> ingest: validate --(bad)--> fleet.events.invalid (DLQ, reason header)
              \--(good)--> TimescaleDB metrics (ON CONFLICT DO NOTHING) --> commit offsets
   --> FastAPI /api/v1/devices, /api/v1/devices/{id}/metrics
```

## Concepts to be able to explain
- **Partitions and keys**: Kafka hashes the key to pick a partition; same key, same partition,
  ordered. We key by `device_id` because rate calculations need one device's samples in order.
- **Consumer groups and offsets**: each group tracks how far it has read per partition. We turn
  auto-commit off and commit only after the database commit.
- **At-least-once + idempotency**: a crash between the DB commit and the offset commit means
  the batch is delivered again. The deterministic `event_id` + unique index make the second
  write a no-op. That is tested in `test_crash_after_db_commit_before_offset_commit_is_safe`.
- **Dead-letter queue**: never silently drop bad data. Keep the original bytes plus why it
  failed and where it came from, so it can be fixed and replayed.
- **Counters vs gauges**: `interface_crc_errors` only goes up until a reboot; a reboot resets it
  and changes `boot_id`. Rates must handle that (M3).
- **Hypertables**: Timescale partitions a table by time into chunks so recent queries are fast
  and old data can be compressed or dropped per chunk.
- **Bounded APIs**: every metrics query has a maximum time range and row limit.
- **Missing is not zero, silent is not healthy**: `value=null` + `missing` flag; devices with no
  recent telemetry are `stale`.

## Try it
```bash
make up        # builds the image and starts Kafka, TimescaleDB, ingest, API, simulator
make demo      # health, device list, CRC counters for leaf-02
make logs
make test-integration   # real Kafka + TimescaleDB via Testcontainers
make down
```

## Interview questions
1. Why commit Kafka offsets after the database write, not before? What fails in each order?
2. Kafka offers exactly-once semantics. Why don't we rely on it for the database write?
3. Why is `value` excluded from `event_id`?
4. What happens to per-device ordering if you add partitions to an existing topic?
5. A device stops sending data. Is it down? List three other explanations.
6. Why must a Timescale unique index include the time column?
