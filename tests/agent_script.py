"""Scripted model responses and a fake InfraGuard API for the agent tests.

The responses are in the Messages API's own format (what ``ScriptedModel`` replays), written
by hand for a known scenario: link leaf-01 <-> spine-01 went down in incident inc-test. They
are not recordings of a real model; they exercise our loop, tools, guardrails and workflow.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

import httpx

_ids = itertools.count(1)


def msg(*content: dict[str, Any], stop: str = "tool_use", tokens: int = 100) -> dict[str, Any]:
    return {
        "id": f"msg_{next(_ids)}",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": list(content),
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": tokens, "output_tokens": tokens // 4},
    }


def text(t: str) -> dict[str, Any]:
    return {"type": "text", "text": t}


def call(name: str, **args: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": args}


def submit(**report: Any) -> dict[str, Any]:
    return msg(call("submit_report", **report))


INCIDENT = {
    "incident_id": "inc-test",
    "state": "open",
    "root_device": "leaf-01",
    "first_seen": "2026-12-10T10:00:00Z",
    "last_seen": "2026-12-10T10:01:00Z",
    "resolved_at": None,
    "merged_into": None,
    "devices": ["leaf-01", "spine-01"],
    "alert_count": 2,
    "alerts": [
        {
            "alert_id": "a1",
            "device_id": "leaf-01",
            "component_id": "Ethernet1",
            "kind": "port_down",
            "at": "2026-12-10T10:00:05Z",
            "detail": {},
        },
        {
            "alert_id": "a2",
            "device_id": "spine-01",
            "component_id": "Ethernet3",
            "kind": "port_down",
            "at": "2026-12-10T10:00:07Z",
            "detail": {},
        },
    ],
    "actions": [],
}

HEALTH = {
    d: {
        "device_id": d,
        "state": "degraded",
        "since": "2026-12-10T10:00:10Z",
        "reasons": ["port down"],
        "evaluated_at": "2026-12-10T10:02:00Z",
        "transitions": [],
    }
    for d in ("leaf-01", "spine-01")
}

METRICS = {
    "device_id": "leaf-01",
    "start": "2026-12-10T09:30:00Z",
    "end": "2026-12-10T10:30:00Z",
    "truncated": False,
    "points": [
        {
            "event_time": f"2026-12-10T10:0{i}:00Z",
            "component_id": "Ethernet1",
            "metric_name": "interface_oper_up",
            "value": v,
            "unit": "bool",
            "quality_flags": [],
        }
        for i, v in enumerate([1.0, 0.0, 0.0])
    ],
}

FINDINGS = {"items": []}

CONFIG = {
    "device_id": "leaf-01",
    "snapshot_hash": "aa",
    "snapshot_at": None,
    "baseline_hash": "aa",
    "approved_by": "trupti",
    "approved_at": None,
    "matches_baseline": True,
    "changes": [],
}


class FakeApi:
    """httpx transport that answers like the InfraGuard API and remembers every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.headers.get("X-API-Key") != "read-key":
            return httpx.Response(401, json={"detail": "invalid API key"})
        routes: dict[str, Any] = {
            "/api/v1/incidents/inc-test": INCIDENT,
            "/api/v1/health": {"counts": {"degraded": 2}, "attention": []},
            "/api/v1/security/findings": FINDINGS,
            "/api/v1/devices/leaf-01/config": CONFIG,
            "/api/v1/devices/leaf-01/metrics": METRICS,
        } | {f"/api/v1/devices/{d}/health": h for d, h in HEALTH.items()}
        if path in routes:
            return httpx.Response(200, json=routes[path])
        return httpx.Response(404, json={"detail": "not found"})

    def client(self) -> httpx.Client:
        return httpx.Client(base_url="http://api", transport=httpx.MockTransport(self.handler))


def crew_script() -> dict[str, list[dict[str, Any]]]:
    """One scripted conversation per role for the link-down incident."""
    return {
        "telemetry_analyst": [
            msg(
                text("Looking at the incident first."), call("get_incident", incident_id="inc-test")
            ),
            msg(
                call("device_health", device_id="leaf-01"),
                call(
                    "device_metrics",
                    device_id="leaf-01",
                    metric="interface_oper_up",
                    minutes=60,
                    end="2026-12-10T10:30:00+00:00",
                ),
            ),
            submit(
                summary="Ethernet1 on leaf-01 and Ethernet3 on spine-01 went down within 2 s.",
                observations=[
                    {
                        "device_id": "leaf-01",
                        "state": "degraded",
                        "observation": "interface_oper_up on Ethernet1 went from 1 to 0",
                    },
                    {
                        "device_id": "spine-01",
                        "state": "degraded",
                        "observation": "port_down alert on Ethernet3",
                    },
                ],
                data_gaps=["no optical power readings"],
            ),
        ],
        "root_cause_investigator": [
            msg(call("get_incident", incident_id="inc-test")),
            submit(
                summary="Both ends of the leaf-01 to spine-01 link went down together.",
                fault_kind="link_down",
                root_device="leaf-01",
                peer_device="spine-01",
                confidence="medium",
                evidence=["port_down on leaf-01 Ethernet1", "port_down on spine-01 Ethernet3"],
            ),
        ],
        "config_security_checker": [
            msg(
                call("security_findings", device_id=None),
                call("device_config_status", device_id="leaf-01"),
            ),
            submit(
                summary="No open findings; leaf-01 matches its approved baseline.",
                config_changed=False,
                devices=[],
                relevant_findings=[],
                risk="none",
            ),
        ],
        "fix_proposer": [
            submit(
                action="check_link",
                target="leaf-01",
                rationale="Both ends of one link went down; no configuration change.",
                risk="low",
                rollback="nothing to undo",
            ),
        ],
    }


def dump(script: list[dict[str, Any]]) -> str:
    return json.dumps(script)
