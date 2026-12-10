"""The language model behind the agents, behind a one-method interface.

Production uses ``ClaudeModel`` (the Anthropic Messages API). Tests and CI use
``ScriptedModel``, which replays responses saved as JSON in the API's own format, so the whole
crew, its guardrails and the workflow run with no API key and no cost. ``RecordingModel``
wraps a real model and saves what it answered, so a live run can be replayed later as a test.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, cast

from anthropic.types.beta import BetaMessage


class ModelClient(Protocol):
    def respond(
        self, *, system: str, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> BetaMessage: ...


class ClaudeModel:
    """Claude through the Messages API, with the agent loop run by us (ADR-021).

    We host the loop ourselves instead of a managed agent service because every tool call
    must pass our guardrails and land in our audit log, and the human approval step lives in
    Temporal, not in the model provider.
    """

    def __init__(
        self,
        client: Any,  # anthropic.Anthropic; typed loosely so tests need no SDK client
        model: str = "claude-opus-5-5",
        effort: str = "medium",
        max_tokens: int = 16_000,
    ) -> None:
        self.client = client
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens

    @classmethod
    def from_env(cls, model: str, effort: str) -> ClaudeModel:
        import anthropic

        # Reads ANTHROPIC_API_KEY (or another configured credential) from the environment.
        return cls(anthropic.Anthropic(max_retries=3), model, effort)

    def respond(
        self, *, system: str, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> BetaMessage:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=list(messages),
            tools=list(tools),
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            # The system prompt and tools are the same on every turn: cache them.
            cache_control={"type": "ephemeral"},
            # If the model declines a request, the API retries it on a fallback model
            # instead of returning nothing.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        return cast(BetaMessage, response)


class ScriptedModel:
    """Replays saved responses in order and remembers what it was asked."""

    def __init__(self, responses: Sequence[dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    @classmethod
    def load(cls, path: Path) -> ScriptedModel:
        return cls(json.loads(path.read_text()))

    def respond(
        self, *, system: str, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> BetaMessage:
        self.requests.append(
            {"system": system, "messages": list(messages), "tools": [t["name"] for t in tools]}
        )
        if not self.responses:
            raise RuntimeError("scripted model has no responses left")
        return BetaMessage.model_validate(self.responses.pop(0))


class RecordingModel:
    """Passes calls through to ``inner`` and appends each response to a JSON file."""

    def __init__(self, inner: ModelClient, path: Path) -> None:
        self.inner = inner
        self.path = path
        self.saved: list[dict[str, Any]] = []

    def respond(
        self, *, system: str, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> BetaMessage:
        response = self.inner.respond(system=system, messages=messages, tools=tools)
        self.saved.append(response.model_dump(mode="json", exclude_none=True))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.saved, indent=1))
        return response
