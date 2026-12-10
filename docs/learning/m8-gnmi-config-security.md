# M8 learning note: gNMI streaming telemetry and configuration security

## What M8 adds
- `infraguard.gnmi`: a read-only gNMI collector (one Subscribe stream per device) with
  reconnect, full-jitter backoff, stale-stream detection and lockout-safe handling of rejected
  credentials ([ADR-016](../adr/016-gnmi-collector.md)); path profiles for OpenConfig and
  SR Linux native models; a gNMI *lab device* that tests and the local stack talk to.
- `infraguard.security`: configuration snapshots over gNMI Get, canonical hashes, approved
  baselines, redacted diffs, policy rules and self-resolving findings
  ([ADR-017](../adr/017-config-snapshots-and-findings.md)).
- `lab/`: a Containerlab topology with three Nokia SR Linux nodes, and a GitHub Actions job
  that deploys it and runs the collector against real devices.
- API: `GET /api/v1/security/findings` and `GET /api/v1/devices/{id}/config`.
- `benchmarks/gnmi_collector.py` and [`docs/results/m8-gnmi-collector.md`](../results/m8-gnmi-collector.md).

## Concepts to be able to explain
- **gNMI** (gRPC Network Management Interface): one protocol to read state (`Get`), stream it
  (`Subscribe`) and change configuration (`Set`), carried over gRPC (HTTP/2 + protobuf).
  Replaces polling SNMP: the device pushes instead of being asked.
- **Paths and models.** Data is addressed by a path into a YANG tree:
  `/interfaces/interface[name=Ethernet1]/state/counters/in-octets`. OpenConfig is a
  vendor-neutral set of models; vendors also have native models with different paths for the
  same fact, which is why the collector has per-platform profiles.
- **SAMPLE vs ON_CHANGE.** Counters change all the time, so sample them every 10 s.
  Interface status rarely changes and must be seen at once, so ask for it on change. With
  SAMPLE, silence is a symptom; with ON_CHANGE, silence is normal.
- **Full-jitter backoff.** After the n-th failure wait a random time between 0 and
  min(60 s, 2^n s). Without the randomness, every collector that lost a device retries at the
  same instants and hits it together ("thundering herd").
- **A stream can be open and dead.** TCP and gRPC keepalives say the connection is up; only
  the absence of data says the device stopped sending. Hence the stale timeout.
- **Lockout safety.** Devices lock accounts after repeated failed logins. A collector that
  retries a wrong password every second locks out the engineers too, at the worst moment.
- **Canonicalisation.** Before comparing two configurations, remove what changes by itself
  and fix what has no meaning (key order, keyed-list order). Keep what does have meaning
  (the order of authentication methods).
- **Baselines are a human decision.** The system can tell you the configuration changed; only
  a person can say the change was intended. Approving is an explicit, recorded act.
- **Unknown is not pass.** A rule that cannot find its setting reports unknown. Treating
  missing data as compliant is how audits miss things.

## What we measured (2026-12-03)
- **Local lab** (4 vCPUs): 100 devices x 32 interfaces at 1 s sampling produced 15,713
  events/s using 41% of one core (about 26 ms of CPU per 1,000 events). After all 100 were
  down for 10 s, sessions were back in median 4.0 s, max 16.1 s.
- **Nokia SR Linux** in Containerlab (CI runner, 2 vCPUs): 3 of 3 devices streamed with the
  native profile; 9 metrics mapped, 11 statistics leaves counted as unmapped. A gNMI server
  restart: streaming again after 6.0 s. An out-of-band interface description change: one diff
  entry at the right path. Re-reading configurations gave identical hashes.
- **What real devices taught us**: root-path Get answers, vendor encodings outside the spec,
  and that rules for one model must not judge another. Each is now a test.
- Full tables: [`docs/results/m8-gnmi-collector.md`](../results/m8-gnmi-collector.md).

## Questions to test yourself
1. Why does the collector reset its backoff only after the first *response*, not after the
   connection opens?
2. A device answers Capabilities but its Subscribe stream sends nothing. What does the
   collector do, and after how long?
3. Why would sharing gRPC connection state between channels delay recovery after a device
   restart?
4. Two configs differ only in the order of `ntp/servers`. Same hash or not? And if they differ
   in the order of `authentication-method`?
5. Why does an unreachable device keep its open findings instead of having them resolved?
6. What would you need before allowing the system to call `Set`?
