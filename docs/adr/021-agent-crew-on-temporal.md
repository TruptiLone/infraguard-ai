# ADR-021: A crew of specialist agents, run as Temporal activities over the public API

- Status: accepted
- Date: 2026-12-10
- Milestone: M11

## Context
M7's incident workflow proposes a fix from four hand-written rules. That is predictable but
blind: it cannot read a device's metrics, notice that a configuration changed just before
the ports went down, or explain itself beyond one sentence. We want investigations that read
the evidence the platform already has and write up what they found, without giving a
language model any way to change the network.

## Options considered
1. **One general agent with every tool.** Simplest to build. One long prompt, many tools, and
   when it is wrong it is hard to tell which part of its reasoning failed.
2. **A hosted agent service** (the provider runs the loop and a sandbox). Less code, but tool
   calls, budgets and the audit trail would live outside our system, and the approval step
   would have to be bridged back into Temporal.
3. **A small crew of specialists, each a tool-use loop we run ourselves, orchestrated by
   Temporal.** More code; every tool call passes our checks and lands in our audit log.

## Decision
Option 3.

- **Four roles.** Telemetry analyst (health, metrics), root-cause investigator (incident,
  health, metrics), configuration/security checker (findings, config status) and fix proposer
  (no tools; reads the other three reports and picks one action from a fixed catalogue).
  Each has a short prompt, only the tools its job needs, and must hand in a report through a
  `submit_report` tool with a strict JSON schema.
- **The agents use the public API, with a read-only key** (`agent_api_key`, scope `read`),
  through a client that only sends GET. They see what a dashboard sees, nothing more.
- **Temporal runs the crew.** The three specialists are parallel activities (each retried at
  most twice: model calls cost money), then the fix proposer, then code checks (ADR-022),
  then the same approve / act / verify steps as M7. A heartbeat after every model turn or tool
  call lets Temporal notice a hung call within two minutes.
- **Budgets per agent**: 8 model turns, 12 tool calls, 60,000 tokens by default. Tool results
  are cut to 12,000 characters; metrics are summarised (first, last, min, max per series).
- **Model**: Claude Opus 5.5 through the Messages API, adaptive thinking, effort `medium`,
  the system prompt and tools cached, server-side fallback if a request is declined. Tools
  are `strict`, so arguments always match their schema.
- **No model, no problem.** Without `ANTHROPIC_API_KEY`, or if every specialist fails, the
  workflow falls back to the M7 rules and says so (`source: "rules"`). Losing the agents costs
  explanation, never the ability to respond.
- **Tests never call a model.** `ScriptedModel` replays responses in the Messages API format;
  `RecordingModel` saves a live run's responses so it can be replayed later as a test.
- **Opt-in for incidents.** `INFRAGUARD_INCIDENT_RESPONDER=agents` makes the correlator start
  the agent workflow instead of the M7 one; the default stays `rules`.

## Consequences
- Each investigation costs model tokens. Nothing in CI or the default compose setup spends
  any; a real evaluation needs a key and an approved budget.
- Prompts are code now: a prompt change can change behaviour as much as a code change, and
  needs the same review. Scripted tests pin the loop and guardrails, not the model's judgement.
- Specialists run in parallel, so an investigation takes about as long as the slowest one.

## How we would know this was wrong
If, measured on the correlation scenarios with real model runs, the crew's root device agrees
with the M7 rules no more often than the rules agree with the ground truth, the crew adds
cost without accuracy. If most investigations end in `investigate` because guardrails reject
the proposal, the reports are not grounded enough to be useful.
