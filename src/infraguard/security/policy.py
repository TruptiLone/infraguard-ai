"""Policy rules over a device's canonical OpenConfig configuration.

Each rule answers *violation*, *pass* or *unknown*. Unknown means the configuration does not
contain what the rule needs (a vendor-native model, or a section the device did not return);
it is reported as a count, never as a pass and never as a finding.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from infraguard.security.canonical import canonical


class Outcome(StrEnum):
    VIOLATION = "violation"
    PASS = "pass"  # noqa: S105 - not a password
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Result:
    rule: str
    severity: str
    outcome: Outcome
    summary: str


_MISSING = object()


def dig(tree: Any, *keys: str) -> Any:
    for k in keys:
        if not isinstance(tree, dict) or k not in tree:
            return _MISSING
        tree = tree[k]
    return tree


def _list(container: Any, name: str) -> list[Any] | None:
    if container is _MISSING:
        return None
    items = dig(container, name)
    return items if isinstance(items, list) else []


Check = Callable[[dict[str, Any]], tuple[Outcome, str]]


def _telnet(system: dict[str, Any]) -> tuple[Outcome, str]:
    enabled = dig(system, "telnet-server", "config", "enable")
    if enabled is _MISSING:
        return Outcome.UNKNOWN, "telnet server setting not present"
    if enabled is True:
        return Outcome.VIOLATION, "telnet is enabled: credentials cross the network in clear text"
    return Outcome.PASS, "telnet disabled"


def _ssh(system: dict[str, Any]) -> tuple[Outcome, str]:
    cfg = dig(system, "ssh-server", "config")
    if cfg is _MISSING:
        return Outcome.UNKNOWN, "ssh server settings not present"
    if cfg.get("enable") is False:
        return Outcome.VIOLATION, "ssh is disabled: no encrypted management access"
    if cfg.get("protocol-version") in ("V1", "V1_V2"):
        return Outcome.VIOLATION, "ssh allows protocol version 1, which is broken"
    return Outcome.PASS, "ssh v2 only"


def _ntp(system: dict[str, Any]) -> tuple[Outcome, str]:
    ntp = dig(system, "ntp")
    if ntp is _MISSING:
        return Outcome.UNKNOWN, "ntp settings not present"
    servers = _list(dig(ntp, "servers"), "server") or []
    if dig(ntp, "config", "enabled") is not True or not servers:
        return Outcome.VIOLATION, "no NTP: log and telemetry timestamps will drift"
    return Outcome.PASS, f"{len(servers)} NTP server(s)"


def _logging(system: dict[str, Any]) -> tuple[Outcome, str]:
    logging_ = dig(system, "logging")
    if logging_ is _MISSING:
        return Outcome.UNKNOWN, "logging settings not present"
    servers = _list(dig(logging_, "remote-servers"), "remote-server") or []
    if not servers:
        return Outcome.VIOLATION, "no remote syslog: logs are lost with the device"
    return Outcome.PASS, f"{len(servers)} remote syslog server(s)"


def _aaa(system: dict[str, Any]) -> tuple[Outcome, str]:
    methods = dig(system, "aaa", "authentication", "config", "authentication-method")
    if methods is _MISSING:
        return Outcome.UNKNOWN, "authentication methods not present"
    if not isinstance(methods, list) or all(str(m).upper() == "LOCAL" for m in methods):
        return Outcome.VIOLATION, "local accounts only: no central control or revocation"
    return Outcome.PASS, "central authentication configured"


def _grpc(system: dict[str, Any]) -> tuple[Outcome, str]:
    servers = _list(dig(system, "grpc-servers"), "grpc-server")
    if servers is None:
        return Outcome.UNKNOWN, "gRPC server settings not present"
    plain = [
        s.get("name", "?")
        for s in servers
        if dig(s, "config", "enable") is True and dig(s, "config", "transport-security") is False
    ]
    if plain:
        return Outcome.VIOLATION, f"gRPC/gNMI without TLS on {', '.join(map(str, plain))}"
    return Outcome.PASS, "gRPC servers use TLS"


RULES: tuple[tuple[str, str, Check], ...] = (
    ("telnet_enabled", "high", _telnet),
    ("ssh_weak", "high", _ssh),
    ("grpc_plaintext", "high", _grpc),
    ("ntp_missing", "medium", _ntp),
    ("remote_logging_missing", "medium", _logging),
    ("local_auth_only", "low", _aaa),
)


def evaluate(config: dict[str, Any], model: str = "openconfig") -> list[Result]:
    """``config`` is a snapshot: ``{"/system": {...}, "/interfaces": {...}}``.

    The rules read OpenConfig. On any other model every rule is unknown: a vendor model can
    share a key name with a different shape, and reading it as OpenConfig produced a false
    violation on SR Linux (docs/results/m8-gnmi-collector.md).
    """
    system = canonical(config).get("/system")
    out = []
    for name, severity, check in RULES:
        if model != "openconfig":
            out.append(
                Result(name, severity, Outcome.UNKNOWN, f"rules cover OpenConfig, not {model}")
            )
            continue
        if not isinstance(system, dict):
            out.append(Result(name, severity, Outcome.UNKNOWN, "no /system configuration"))
            continue
        outcome, summary = check(system)
        out.append(Result(name, severity, outcome, summary))
    return out
