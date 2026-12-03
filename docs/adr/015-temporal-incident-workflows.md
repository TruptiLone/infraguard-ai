# ADR-015: Temporal for incident-response workflows and scheduled retraining

- Status: accepted
- Date: 2026-12-03
- Milestone: M7

## Context
After an incident is opened, the response takes minutes to hours: collect evidence, propose a
fix, wait for a person to approve it, apply it, wait, and check that it worked. Each step can
fail, and the process waiting for approval can restart. The M5 detectors also need retraining
on a schedule, with retries and a record of each run.

## Options considered
1. **Code in the correlation service** with timers and state in the database. Every timer,
   retry and restart case is ours to write and test.
2. **Cron plus a status table.** Fine for retraining, poor for a multi-step flow that waits
   on a human.
3. **Temporal**: workflows as ordinary code whose progress is recorded as a history, durable
   timers, retries per step, signals for approvals, queries for status, and schedules.

## Decision
Option 3, kept off the data path: Kafka and Spark move telemetry; Temporal only runs the
slow, human-paced processes around an incident. If Temporal is down, ingest, health and
correlation keep working; only new workflows are not started (the error is logged).

- **One workflow per incident.** The workflow ID is the incident ID and duplicates are
  rejected, so the correlator can try to start it every cycle and only the first succeeds.
- **Settle first.** The workflow waits 120 s (the correlation window) before reading the
  incident, because a young incident may still merge into an older one. A merged or resolved
  incident closes without action.
- **Guardrails.** Nothing is changed without an `approve` signal from a named person
  (`python -m infraguard.workflows approve <incident> --by <name>`). No decision within 4 h
  means *escalated*, never a default yes. The first decision counts. Every step is an
  append-only row in `incident_actions`.
- **Dry-run remediation.** Until config access exists (M8), "apply" records what it would do
  and changes nothing. Verification reads health again after 5 minutes; "fixed" needs the
  incident resolved or every involved device healthy, and missing health data is not a fix.
- **Retraining** is a Temporal Schedule (`schedule-retrain`, 02:00 daily) running the M5
  trainer as an activity with 2 attempts. The trainer needs the `ml` extra and the Cisco data,
  so this worker runs on a machine that has both; the compose image does not include them.
- **Tests** run on Temporal's time-skipping test server in CI, so a 4-hour timeout takes
  milliseconds. Activities are faked there; the database activities have their own test.

## Consequences
- One more service to run (`docker compose --profile workflows up` starts a dev server with
  in-memory state). A real deployment needs a persistent Temporal cluster or Temporal Cloud.
- Workflow code must be deterministic: no I/O, clocks or randomness outside activities.
  Changing the order of steps in a running workflow needs versioning (`workflow.patched`).
- Approvals have no web endpoint yet: write endpoints wait for authentication (M9).

## How we would know this was wrong
If the workflows stay this simple (no human wait, no long timers), a plain job queue would be
less to operate. If approvals need to happen from chat or a ticket system, add a signal sender
there rather than a second state machine.
