# ADR-017: Canonical config hashes, approved baselines and findings that resolve themselves

- Status: accepted
- Date: 2026-12-03
- Milestone: M8

## Context
An unexpected configuration change is one of the most common causes of network incidents,
and an insecure setting (telnet on, no remote logging, gNMI without TLS) is one of the most
common audit findings. We want to know when a device's configuration differs from what a
person approved, what exactly changed, and which settings break policy. We must not raise an
alarm for things that change by themselves (counters, timestamps, list order).

## Options considered
1. **Text diffs of `show running-config`.** Familiar, but noisy (timestamps, ordering) and
   vendor-specific to parse.
2. **Structured snapshots over gNMI Get**, normalised and hashed, with structural diffs.
3. **Streaming config changes (ON_CHANGE on config paths).** Faster, but not every device
   supports it and a missed notification would be a silent gap; a periodic snapshot is the
   ground truth either way.

## Decision
Option 2, every 5 minutes, from a separate security service using the same targets file.

- **Canonical form**: strip YANG module prefixes, drop `state` / `counters` / `statistics`,
  sort keyed lists by identity (name, address, ...). Keep the order of plain lists, because
  in `authentication-method: [TACACS, LOCAL]` the order *is* the policy. SHA-256 of the
  canonical JSON is the configuration's identity.
- **Snapshots** are stored only when the hash changes, so the table is a change history.
- **Baselines** are explicit: `python -m infraguard.security approve <device> --by <name>`.
  No baseline is an *info* finding, not silence.
- **Findings** have stable IDs (device, kind, rule). Each cycle opens what it found and
  resolves what it checked and did not find. A device we could not read keeps its findings
  and gets `config_unreachable`: not being able to look is not the same as all clear.
- **Policy rules** read the OpenConfig model and answer violation, pass or *unknown*. A
  vendor-native model makes rules unknown (counted), never a false pass.
- **Diffs** name paths and redact values of secret-looking keys (passwords, keys,
  communities, hashes), also inside added or removed subtrees.
- **Collector evidence**: stale telemetry and rejected credentials become findings; rejections
  on three or more devices within 5 minutes become one fleet-level finding (rotated secret or
  lockout).

## Consequences
- Detection latency is up to the snapshot interval (5 minutes). Fine for drift and audit;
  real-time change alerts would need ON_CHANGE subscriptions on config paths.
- Policy rules only cover OpenConfig. SR Linux native configs are hashed and diffed, but the
  rules report unknown until a native mapping exists.
- Findings are not yet alerts for the correlator; M11's agents read them through the API.

## How we would know this was wrong
Unapproved-change findings that nobody can explain (a volatile field we did not strip), or
operators approving baselines without reading the diff. The first needs a rule in the
canonicaliser; the second needs approval to show the diff first.
