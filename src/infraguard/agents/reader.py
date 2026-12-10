"""The agents' only way to see the network: GET requests to the InfraGuard API.

Like giving a new colleague a visitor badge instead of the master key: the agents use the same
public API as any dashboard, with a key that has the ``read`` scope only (ADR-019), so even a
confused or manipulated agent cannot change anything. This class has no method that sends
anything other than GET, and every answer is cut to a size the model can read.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

MAX_CHARS = 12_000  # per tool result: enough for an incident or a device's metrics summary


class ReaderError(Exception):
    """The API refused or failed; the agent sees the message, never a stack trace."""


class InfraGuardReader:
    def __init__(self, client: httpx.Client, api_key: str, *, owns_client: bool = False) -> None:
        self._client = client
        self._owns = owns_client  # close the client on exit only if we created it
        self._headers = {"X-API-Key": api_key} if api_key else {}

    @classmethod
    def connect(cls, base_url: str, api_key: str, timeout: float = 10.0) -> InfraGuardReader:
        return cls(httpx.Client(base_url=base_url, timeout=timeout), api_key, owns_client=True)

    def __enter__(self) -> InfraGuardReader:
        return self

    def __exit__(self, *exc: object) -> None:
        if self._owns:
            self._client.close()

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not path.startswith("/api/v1/"):
            raise ReaderError(f"path outside the read API: {path}")
        query = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            r = self._client.get(path, params=query, headers=self._headers)
        except httpx.HTTPError as e:
            raise ReaderError(f"API unreachable: {type(e).__name__}") from e
        if r.status_code == 404:
            raise ReaderError(f"not found: {path}")
        if r.status_code >= 400:
            raise ReaderError(f"API answered {r.status_code} for {path}")
        return r.json()


def clip(value: Any, limit: int = MAX_CHARS) -> str:
    """JSON text of ``value``, cut to ``limit`` characters with a marker saying so."""
    text = json.dumps(value, default=str, separators=(",", ":"))
    if len(text) <= limit:
        return text
    return text[:limit] + f"... [truncated: {len(text) - limit} more characters]"
