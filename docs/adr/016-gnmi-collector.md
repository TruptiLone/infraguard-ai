# ADR-016: A read-only gNMI collector with jittered backoff, stale detection and lockout safety

- Status: accepted
- Date: 2026-12-03
- Milestone: M8

## Context
Until M8, telemetry came from the simulator or a dataset replay. Real network devices push
telemetry over gNMI: a gRPC stream that the collector opens and keeps open. Streams fail in
ways a batch job never sees:

- the device reboots or its gNMI server restarts (the stream ends with an error);
- the device stays connected but stops sending (a hung telemetry process);
- the credentials change, and every retry is a failed login on the device;
- many devices fail at once (a power event), and every collector reconnects at once.

The collector must also never change a device: monitoring that can write is a much bigger
risk than monitoring that cannot.

## Options considered
1. **gNMIc** (the OpenConfig CLI collector) writing to Kafka. Mature, but the failure
   handling and mapping would be configuration we cannot unit test, and the behaviour we want
   to learn and show is exactly the part it hides.
2. **pygnmi's client.** Synchronous, one thread per device, and its reconnect behaviour is
   not ours to control.
3. **Our own asyncio collector** on the generated gNMI stubs (from pygnmi, BSD-3) and
   `grpc.aio`: one task per device, explicit state machine, tests against a real gRPC server.

## Decision
Option 3.

- **Read-only by construction.** The client module wraps only Capabilities, Get and Subscribe.
  Tests assert the lab device saw zero Set calls.
- **Subscribe** in STREAM mode: SAMPLE every 10 s for counters and gauges, ON_CHANGE for
  interface status and boot time. Events keep the schema of ADR-004 with `source = gnmi`.
- **Profiles** map device paths to metrics: OpenConfig and SR Linux native today. Unknown
  leaves are counted, not guessed.
- **Backoff**: 1 s doubling to 60 s with *full jitter* (a random wait between 0 and the
  ceiling), reset after the first response. Jitter spreads a fleet's reconnects out.
- **Stale streams**: no response for three sample intervals means stale; the collector cancels
  and reconnects, and counts it.
- **Rejected credentials**: wait 15 minutes, and after three rejections in a row stop and
  report `auth_failed` instead of retrying. A collector must not lock out the account a human
  needs during an incident.
- **One connection state per channel** (`grpc.use_local_subchannel_pool`). Without it, gRPC
  shares connection state per address across channels, and a new channel to a device that just
  came back fails at once with the old connection's error (found by an integration test).
- **TLS**: `tls` with a pinned CA, or `skip-verify` for labs whose devices make their own
  certificates. Python gRPC cannot turn verification off, so skip-verify trusts the certificate
  the device presents at connect time. That is lab-only and documented as such.

## Consequences
- We own the reconnect logic and its tests (unit tests drive a real gRPC server through stall,
  drop, restart, wrong password and three TLS cases).
- Status per device is written to `gnmi_targets` every 10 s, so the security service and the
  API can see stale or locked-out devices.
- Per-device asyncio tasks in one process: fine for tens to hundreds of devices (measured in
  `docs/results/m8-gnmi-collector.md`); beyond that, shard targets across collector replicas.

## How we would know this was wrong
Collector CPU per event growing faster than the device count, or a vendor whose streams need
features we do not handle (POLL mode, gNMI extensions, dial-out). Then reconsider gNMIc for
transport, keeping our mapping and status logic.
