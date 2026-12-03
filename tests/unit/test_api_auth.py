"""API keys (ADR-019): open health and metrics, fail closed, 401 vs 403. No database needed."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from infraguard.api.__main__ import main as api_main
from infraguard.api.app import create_app
from infraguard.api.auth import KeyRing, hash_key, new_key
from infraguard.common.settings import ApiKeyConfig, Settings

READER = new_key("reader")
WRITER = new_key("writer")
KEYS = [
    {"name": "reader", "hash": hash_key(READER), "scopes": ["read"]},
    {"name": "writer", "hash": hash_key(WRITER), "scopes": ["write"]},
]


class NoDatabase:
    """Stands in for the pool: any route that gets past auth fails with a 500."""

    def connection(self, *a: Any, **kw: Any) -> Any:
        raise RuntimeError("no database in unit tests")

    def close(self) -> None:
        pass


def client(keys: list[dict[str, Any]]) -> TestClient:
    settings = Settings(_env_file=None, api_keys=keys)  # type: ignore[arg-type]
    app = create_app(settings, lambda s: NoDatabase())  # type: ignore[arg-type,return-value]
    return TestClient(app, raise_server_exceptions=False)


def test_health_and_metrics_need_no_key() -> None:
    with client(KEYS) as c:
        assert c.get("/health/live").status_code == 200
        assert c.get("/metrics").status_code == 200


def test_missing_wrong_and_out_of_scope_keys() -> None:
    with client(KEYS) as c:
        r = c.get("/api/v1/devices")
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "X-API-Key"
        assert c.get("/api/v1/devices", headers={"X-API-Key": READER + "x"}).status_code == 401
        assert c.get("/api/v1/devices", headers={"X-API-Key": WRITER}).status_code == 403
        # A valid key gets past auth to the handler (which then has no database).
        assert c.get("/api/v1/devices", headers={"X-API-Key": READER}).status_code == 500
        # Every /api/v1 route is protected, including ones with path parameters.
        for path in ["/api/v1/devices/leaf-01/metrics", "/api/v1/incidents/x", "/api/v1/health"]:
            assert c.get(path).status_code == 401


def test_no_configured_keys_refuses_everything() -> None:
    with client([]) as c:
        assert c.get("/api/v1/devices", headers={"X-API-Key": READER}).status_code == 401
        assert c.get("/health/live").status_code == 200


def test_keys_are_named_random_and_only_their_hash_is_kept() -> None:
    a, b = new_key("grafana"), new_key("grafana")
    assert a != b
    assert a.startswith("ig_grafana_")
    assert len(a) > 40
    ring = KeyRing([ApiKeyConfig(name="grafana", hash=hash_key(a))])
    assert ring.lookup(a) is not None
    assert ring.lookup(b) is None
    assert a not in repr(ring.lookup(a))


def test_bad_key_configuration_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown scopes"):
        KeyRing([ApiKeyConfig(name="x", hash=hash_key("k"), scopes=frozenset({"admin"}))])
    with pytest.raises(ValueError, match="duplicate API key name"):
        Settings(_env_file=None, api_keys=[KEYS[0], KEYS[0]])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="hash"):
        Settings(_env_file=None, api_keys=[{"name": "x", "hash": "plaintext-key"}])  # type: ignore[list-item]


def test_keys_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFRAGUARD_API_KEYS", json.dumps(KEYS))
    (reader, writer) = Settings(_env_file=None).api_keys
    assert (reader.name, writer.scopes) == ("reader", frozenset({"write"}))


def test_new_key_command_prints_a_working_entry(capsys: pytest.CaptureFixture[str]) -> None:
    assert api_main(["new-key", "--name", "alice", "--scopes", "read,write"]) == 0
    key_line, entry_line = capsys.readouterr().out.splitlines()
    key = key_line.rsplit(" ", 1)[1]
    entry = json.loads(entry_line.split(": ", 1)[1])
    assert entry == {"name": "alice", "hash": hash_key(key), "scopes": ["read", "write"]}
    with pytest.raises(SystemExit):
        api_main(["new-key", "--name", "bob", "--scopes", "root"])


def test_not_ready_until_the_database_answers() -> None:
    with client(KEYS) as c:
        r = c.get("/health/ready")
        assert (r.status_code, r.json()["dependency"]) == (503, "database")
