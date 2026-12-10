"""Read-only tools the agents may call, each a thin wrapper over one GET endpoint.

Every tool has a strict JSON schema (the model's arguments must match it exactly) and every
identifier is checked against a pattern before it goes into a URL, so an argument like
``../admin`` or ``leaf-01?state=x`` never reaches the API.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from infraguard.agents.reader import InfraGuardReader, ReaderError

ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


def _id(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not ID.match(value):
        raise ReaderError(f"invalid {key}: expected letters, digits and . _ : - only")
    return value


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    properties: dict[str, Any]
    run: Callable[[InfraGuardReader, dict[str, Any]], Any]

    def param(self) -> dict[str, Any]:
        """The tool definition sent to the model (strict: arguments must match the schema)."""
        return {
            "name": self.name,
            "description": self.description,
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": self.properties,
                "required": sorted(self.properties),
                "additionalProperties": False,
            },
        }


_DEVICE = {"device_id": {"type": "string", "description": "Device name, e.g. leaf-01"}}


def _fleet_health(r: InfraGuardReader, a: dict[str, Any]) -> Any:
    return r.get("/api/v1/health")


def _device_health(r: InfraGuardReader, a: dict[str, Any]) -> Any:
    return r.get(f"/api/v1/devices/{_id(a, 'device_id')}/health", {"transitions": 10})


def summarise_metrics(series: dict[str, Any]) -> dict[str, Any]:
    """Per (metric, component): count, first, last, min, max. Raw points cost too many tokens
    and the agent needs the shape of the series, not every sample."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in series.get("points", []):
        groups.setdefault((p["metric_name"], p.get("component_id") or "-"), []).append(p)
    out = []
    for (metric, component), pts in sorted(groups.items()):
        values = [p["value"] for p in pts if p.get("value") is not None]
        out.append(
            {
                "metric": metric,
                "component": component,
                "samples": len(pts),
                "first_at": pts[0]["event_time"],
                "last_at": pts[-1]["event_time"],
                "first": values[0] if values else None,
                "last": values[-1] if values else None,
                "min": min(values) if values else None,
                "max": max(values) if values else None,
                "unit": pts[0].get("unit"),
            }
        )
    return {
        "device_id": series.get("device_id"),
        "start": series.get("start"),
        "end": series.get("end"),
        "truncated": series.get("truncated", False),
        "series": out,
    }


def _device_metrics(r: InfraGuardReader, a: dict[str, Any]) -> Any:
    minutes = a.get("minutes")
    if not isinstance(minutes, int) or not 1 <= minutes <= 240:
        raise ReaderError("minutes must be an integer from 1 to 240")
    metric = a.get("metric")
    if metric is not None and (not isinstance(metric, str) or not ID.match(metric)):
        raise ReaderError("invalid metric name")
    params: dict[str, Any] = {"metric": metric}
    end = a.get("end")
    if end is not None:
        try:
            end_at = datetime.fromisoformat(str(end))
        except ValueError as e:
            raise ReaderError("end must be an ISO-8601 time") from e
        params |= {"end": end_at.isoformat(), "start": (end_at - timedelta(minutes=minutes))}
    else:
        params["start"] = None  # the API's default window ends now
    series = r.get(f"/api/v1/devices/{_id(a, 'device_id')}/metrics", params)
    return summarise_metrics(series)


def _incident(r: InfraGuardReader, a: dict[str, Any]) -> Any:
    return r.get(f"/api/v1/incidents/{_id(a, 'incident_id')}")


def _findings(r: InfraGuardReader, a: dict[str, Any]) -> Any:
    device = a.get("device_id")
    params = {"state": "open", "limit": 50}
    if device is not None:
        params["device_id"] = _id(a, "device_id")
    return r.get("/api/v1/security/findings", params)


def _config(r: InfraGuardReader, a: dict[str, Any]) -> Any:
    return r.get(f"/api/v1/devices/{_id(a, 'device_id')}/config")


READ_TOOLS: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool(
            "fleet_health",
            "Health state counts for the whole fleet and the devices that need attention.",
            {},
            _fleet_health,
        ),
        Tool(
            "device_health",
            "One device's current health state, its reasons and its last 10 state changes.",
            _DEVICE,
            _device_health,
        ),
        Tool(
            "device_metrics",
            "Summary (samples, first, last, min, max) of a device's metrics over a window. "
            "Pass metric=null for all metrics, end=null for a window ending now, or an "
            "ISO-8601 end time to look at the past.",
            _DEVICE
            | {
                "metric": {"type": ["string", "null"], "description": "e.g. interface_oper_up"},
                "minutes": {"type": "integer", "description": "Window length, 1 to 240"},
                "end": {"type": ["string", "null"], "description": "ISO-8601 end, or null"},
            },
            _device_metrics,
        ),
        Tool(
            "get_incident",
            "An incident with its devices, alerts (device, component, kind, time) and the "
            "actions taken so far.",
            {"incident_id": {"type": "string"}},
            _incident,
        ),
        Tool(
            "security_findings",
            "Open configuration and security findings, for one device or (device_id=null) all.",
            {"device_id": {"type": ["string", "null"]}},
            _findings,
        ),
        Tool(
            "device_config_status",
            "Whether a device's configuration matches its approved baseline, and the changed "
            "paths (secret values are redacted).",
            _DEVICE,
            _config,
        ),
    )
}

ID_KEYS = frozenset({"device_id", "root_device"})
ID_LIST_KEYS = frozenset({"devices"})


def observed_ids(value: Any, out: set[str] | None = None) -> set[str]:
    """Every device ID that appears in an API answer. A report may only name these."""
    out = set() if out is None else out
    if isinstance(value, dict):
        for k, v in value.items():
            if k in ID_KEYS and isinstance(v, str):
                out.add(v)
            elif k in ID_LIST_KEYS and isinstance(v, list):
                out.update(x for x in v if isinstance(x, str))
            else:
                observed_ids(v, out)
    elif isinstance(value, list):
        for v in value:
            observed_ids(v, out)
    return out


def select(names: Iterable[str]) -> dict[str, Tool]:
    return {n: READ_TOOLS[n] for n in names}
