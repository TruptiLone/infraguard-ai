"""API key authentication (ADR-019).

Clients send ``X-API-Key: <key>``. The service is configured with the SHA-256 of each key,
never the key itself, so a leaked config map or environment dump does not leak a key.
Keys are long random strings, so an unsalted fast hash is enough: there is nothing to
brute-force that would be faster than guessing the key itself.

Health and metrics endpoints stay open (probes and Prometheus); everything under
``/api/v1`` needs a key with the route's scope. No configured keys means every request
is refused: the service fails closed, never open.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable, Iterable

from fastapi import HTTPException, Request, Security
from fastapi.security import APIKeyHeader
from prometheus_client import Counter

from infraguard.common.settings import ApiKeyConfig

HEADER = "X-API-Key"
SCOPES = frozenset({"read", "write"})  # write: decisions on agent proposals (M11)

AUTH_FAILURES = Counter("infraguard_api_auth_failures_total", "Refused API requests", ["reason"])

_header = APIKeyHeader(name=HEADER, auto_error=False, description="InfraGuard API key")


def hash_key(key: str) -> str:
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()


def new_key(name: str) -> str:
    """A key that names its client, so a key found in a log can be traced and revoked."""
    return f"ig_{name}_{secrets.token_urlsafe(32)}"


class KeyRing:
    def __init__(self, keys: Iterable[ApiKeyConfig]) -> None:
        self._by_hash = {k.hash: k for k in keys}
        for k in self._by_hash.values():
            if unknown := k.scopes - SCOPES:
                raise ValueError(f"API key {k.name}: unknown scopes {sorted(unknown)}")

    def __len__(self) -> int:
        return len(self._by_hash)

    def lookup(self, key: str) -> ApiKeyConfig | None:
        # The dict lookup compares digests of the presented key, not the key itself, so
        # its timing tells an attacker nothing about how close a guess was.
        return self._by_hash.get(hash_key(key))


def requires(ring: KeyRing, scope: str) -> Callable[..., ApiKeyConfig]:
    """FastAPI dependency: the calling client, or 401 (no or unknown key) / 403 (scope)."""
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope}")

    def dependency(request: Request, key: str | None = Security(_header)) -> ApiKeyConfig:
        if not key:
            AUTH_FAILURES.labels("missing").inc()
            raise HTTPException(401, "missing API key", headers={"WWW-Authenticate": HEADER})
        client = ring.lookup(key)
        if client is None:
            AUTH_FAILURES.labels("unknown").inc()
            raise HTTPException(401, "invalid API key", headers={"WWW-Authenticate": HEADER})
        if scope not in client.scopes:
            AUTH_FAILURES.labels("scope").inc()
            raise HTTPException(403, f"API key {client.name} lacks scope {scope}")
        request.state.client = client.name
        return client

    return dependency
