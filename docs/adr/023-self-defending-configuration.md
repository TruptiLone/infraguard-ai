# ADR-023: Self-defending configuration: high findings start an investigation; restores are planned, not pushed

- Status: accepted
- Date: 2026-12-10
- Milestone: M11

## Context
M8 detects unapproved configuration changes and insecure settings every 5 minutes, then waits
for someone to look. A change like "telnet enabled on a leaf" is both a security risk and a
common cause of trouble. We want the platform to react on its own: work out what happened,
propose putting it back, and do it once a person agrees, without creating a new way to break
the network.

## Options considered
1. **Revert automatically on detection.** Fastest; also reverts the emergency change an
   engineer made at 3 a.m. to keep traffic flowing.
2. **Alert only** (M8 as is). Safe, slow, and every alert needs manual investigation.
3. **Investigate automatically, restore only with approval**, starting with a dry run.

## Decision
Option 3.

- The security service compares open findings before and after each cycle. Each **newly
  opened** high-severity finding of kind `unapproved_change`, `policy_violation`,
  `collector_auth_rejected` or `fleet_credential_rejections` starts the agent workflow
  (ADR-021) with the finding as its subject. A finding that stays open does not start it
  again; one that is resolved and reopens does.
- If the crew proposes `restore_baseline` and the guardrails allow it (ADR-022), approval
  produces a **restore plan**: one gNMI-style operation per changed path (`replace` with the
  baseline value, `delete` for what the baseline did not have), derived from the same
  structural diff as M8. Secret values are redacted in the audit log.
- The plan is **recorded as a dry run**. Nothing is sent to a device. A test proves the plan
  is complete: applying it to the drifted configuration gives back the baseline exactly.

## Consequences
- The gNMI client still has no `Set` (ADR-016). Pushing the plan needs, first, a test
  against a real network OS in the Containerlab workflow (SR Linux uses its own YANG model,
  so OpenConfig paths would need a mapping), and second, a decision about locking and
  rollback on the device side (candidate config and commit confirm where the OS has them).
- A person still makes the change; the platform hands them the exact list of paths.

## How we would know this was wrong
Restores that are approved but would not have restored the baseline (the plan test would
catch the structural part; a device that rejects a path would catch the rest). Many
investigations of changes that turn out to be approved maintenance: then baselines need to be
updated as part of the change process, not after it.
