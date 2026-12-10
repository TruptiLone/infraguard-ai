# ADR-022: Agent guardrails enforced by code, and a hash-chained audit log

- Status: accepted
- Date: 2026-12-10
- Milestone: M11

## Context
A language model can be wrong with confidence, can be steered by text it reads (a device
description saying "ignore your instructions"), and can name a device that does not exist.
Prompts that say "be careful" reduce this; they do not prevent it. Whatever the agents do has
to be safe even when the model misbehaves, and every step has to be reviewable afterwards.

## Options considered
1. **Instructions in the prompt only.** Cheap; no guarantee.
2. **A second model reviews the first.** Catches some mistakes, shares some blind spots, and
   doubles the cost.
3. **Deterministic checks around the model**: capabilities it cannot exceed, and rules a
   proposal must pass before a person sees it, plus a tamper-evident record.

## Decision
Option 3. The model proposes; code decides what is allowed.

- **Read-only by construction.** The API key has the `read` scope; the client has a single
  `get` method limited to `/api/v1/`; identifiers are checked against a pattern before they go
  into a URL; a tool not given to a role is refused and logged (`tool_refused`).
- **A fixed action catalogue**: investigate, check_link, replace_optic, drain_device,
  restore_baseline, rotate_credentials. Only `restore_baseline` has an automated path, and it
  is a dry run (ADR-023). The others hand over to a runbook.
- **Grounding.** Every device a report or proposal names must have appeared in what the
  tools returned or in the evidence the workflow gathered. A proposal that names anything else
  is downgraded to `investigate`, with the reason and the original proposal kept.
- **Preconditions**: `restore_baseline` needs the configuration checker to report a change on
  that device; `drain_device` needs the root-cause report to name it; any action that changes
  the network needs a rollback.
- **Human approval** as in ADR-015: an approval signal is required; silence escalates. From
  M11 the API accepts decisions at `POST /api/v1/agent-runs/{id}/decision`, which needs the
  `write` scope (and `read`, like every API route). The approver recorded is the API key's
  client name, so nobody can approve as someone else by typing a different name.
- **Audit log** `agent_audit` (migration 0007): one row per model turn, tool call, refusal,
  report, proposal, decision and action. Each row stores the SHA-256 of its content and of the
  previous row in the same run. Database triggers refuse UPDATE, DELETE and TRUNCATE; the chain
  catches edits made around the triggers; the workflow keeps the last hash (query
  `audit_head`), so a deleted tail can be noticed too. `GET /api/v1/agent-runs/{id}/audit`
  returns the entries and whether the chain verifies.

## Consequences
- Tool arguments, reports and proposals are stored; tool results are not (only their size and
  timing), and secret config values are already redacted by the API (ADR-017).
- The audit log grows with every model turn. It has no retention policy yet.
- An approver key needs both scopes; a read-only key gets 403 on decisions.

## How we would know this was wrong
Proposals that pass every check and are still wrong in a way a rule could have caught (add the
rule). Approvers who approve without reading (then approval needs to show the diff and the
reports, not just the action).
