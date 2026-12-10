"""One agent's tool-use loop, with the guardrails enforced by code, not by the prompt.

The loop is the agent's "shift": it may look things up with its own tools, a limited number
of times, within a token budget, and it ends the shift by handing in a report through the
``submit_report`` tool. Anything outside that (a tool it was not given, too many calls, no
report) is refused or ends the run, and every step is reported to ``on_event`` for the audit
log. The model never sees an exception or a stack trace, only a short error message.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from anthropic.types.beta import BetaMessage

from infraguard.agents.model import ModelClient
from infraguard.agents.reader import InfraGuardReader, ReaderError, clip
from infraguard.agents.tools import Tool, observed_ids

SUBMIT = "submit_report"
NUDGE = (
    "You have not handed in a report. Call submit_report now with what you have found; "
    "say what you could not determine instead of guessing."
)

OnEvent = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class Budget:
    max_turns: int = 8
    max_tool_calls: int = 12
    max_tokens: int = 60_000


@dataclass(frozen=True, slots=True)
class AgentSpec:
    role: str
    system: str
    tools: tuple[str, ...]
    report: dict[str, Any]  # JSON-schema properties of the report; all are required

    def submit_tool(self) -> dict[str, Any]:
        return {
            "name": SUBMIT,
            "description": "Hand in your final report. Call it exactly once, at the end.",
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": self.report,
                "required": sorted(self.report),
                "additionalProperties": False,
            },
        }


@dataclass
class AgentRun:
    role: str
    status: str = "running"  # submitted | no_report | budget_exceeded | refused | model_error
    report: dict[str, Any] | None = None
    turns: int = 0
    tool_calls: int = 0
    refused_tools: list[str] = field(default_factory=list)
    observed: set[str] = field(default_factory=set)
    input_tokens: int = 0
    output_tokens: int = 0
    error: str = ""

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def _count(run: AgentRun, msg: BetaMessage) -> None:
    u = msg.usage
    run.input_tokens += (
        u.input_tokens + (u.cache_read_input_tokens or 0) + (u.cache_creation_input_tokens or 0)
    )
    run.output_tokens += u.output_tokens


def _missing(report: Mapping[str, Any], schema: Mapping[str, Any]) -> list[str]:
    # The API enforces strict schemas for real models; this catches replayed or edited ones.
    return sorted(k for k in schema if k not in report)


def run_agent(
    spec: AgentSpec,
    task: str,
    model: ModelClient,
    reader: InfraGuardReader | None,
    tools: Mapping[str, Tool],
    budget: Budget = Budget(),
    on_event: OnEvent = lambda _a, _d: None,
) -> AgentRun:
    allowed = {n: tools[n] for n in spec.tools}
    defs = [t.param() for t in allowed.values()] + [spec.submit_tool()]
    messages: list[dict[str, Any]] = [{"role": "user", "content": task}]
    run = AgentRun(spec.role)
    nudged = False

    while run.status == "running":
        if run.turns >= budget.max_turns:
            run.status = "no_report"
            run.error = f"no report after {budget.max_turns} turns"
            break
        if run.tokens >= budget.max_tokens:
            run.status = "budget_exceeded"
            run.error = f"used {run.tokens} of {budget.max_tokens} tokens"
            break
        run.turns += 1
        try:
            msg = model.respond(system=spec.system, messages=messages, tools=defs)
        except Exception as e:  # the caller decides whether to retry or fall back
            run.status = "model_error"
            run.error = f"{type(e).__name__}: {e}"[:300]
            break
        _count(run, msg)
        on_event(
            "model_turn",
            {
                "turn": run.turns,
                "stop": msg.stop_reason,
                "model": msg.model,
                "in": run.input_tokens,
                "out": run.output_tokens,
            },
        )
        if msg.stop_reason == "refusal":
            run.status = "refused"
            break
        # Pass the content back unchanged (thinking blocks included), as the API requires.
        messages.append(
            {
                "role": "assistant",
                "content": [b.model_dump(mode="json", exclude_none=True) for b in msg.content],
            }
        )
        uses = [b for b in msg.content if b.type == "tool_use"]
        if not uses:
            if nudged or msg.stop_reason == "max_tokens":
                run.status = "no_report"
                run.error = "ended without calling submit_report"
                break
            nudged = True
            messages.append({"role": "user", "content": NUDGE})
            continue

        results: list[dict[str, Any]] = []
        for use in uses:
            args = dict(use.input) if isinstance(use.input, dict) else {}
            text, is_error = _execute(run, spec, use.name, args, reader, allowed, budget, on_event)
            results.append(
                {"type": "tool_result", "tool_use_id": use.id, "content": text}
                | ({"is_error": True} if is_error else {})
            )
        messages.append({"role": "user", "content": results})
    return run


def _execute(
    run: AgentRun,
    spec: AgentSpec,
    name: str,
    args: dict[str, Any],
    reader: InfraGuardReader | None,
    allowed: Mapping[str, Tool],
    budget: Budget,
    on_event: OnEvent,
) -> tuple[str, bool]:
    if name == SUBMIT:
        if missing := _missing(args, spec.report):
            return f"report is missing {', '.join(missing)}; submit again", True
        run.report = args
        run.status = "submitted"
        on_event("report", {"report": args})
        return "report received", False
    if name not in allowed or reader is None:
        run.refused_tools.append(name)
        on_event("tool_refused", {"tool": name, "args": args})
        return f"tool {name} is not available to the {spec.role}", True
    if run.tool_calls >= budget.max_tool_calls:
        on_event("tool_refused", {"tool": name, "reason": "tool call budget"})
        return "tool call budget used up: submit your report now", True
    run.tool_calls += 1
    started = time.perf_counter()
    try:
        value = allowed[name].run(reader, args)
    except ReaderError as e:
        on_event("tool_call", {"tool": name, "args": args, "ok": False, "error": str(e)})
        return str(e), True
    observed_ids(value, run.observed)
    text = clip(value)
    on_event(
        "tool_call",
        {
            "tool": name,
            "args": args,
            "ok": True,
            "chars": len(text),
            "ms": round((time.perf_counter() - started) * 1000, 1),
        },
    )
    return text, False
