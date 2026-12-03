"""Plain data passed between workflows and activities (serialised by Temporal as JSON)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class IncidentInput:
    incident_id: str
    settle_s: int = 120  # let correlation settle first: a young incident may still merge
    approval_timeout_s: int = 4 * 3600  # then escalate instead of waiting forever
    verify_after_s: int = 300  # give a fix time to show up in telemetry


@dataclass
class Evidence:
    incident_id: str
    state: str  # open | resolved | merged | missing
    root_device: str | None = None
    devices: list[str] = field(default_factory=list)
    alert_kinds: dict[str, int] = field(default_factory=dict)
    health: dict[str, str] = field(default_factory=dict)  # device -> current health state


@dataclass
class Proposal:
    incident_id: str
    action: str  # e.g. "check_link", "drain_device", "investigate"
    target: str
    rationale: str


@dataclass
class Decision:
    approved: bool
    approver: str
    note: str = ""


@dataclass
class AuditEntry:
    incident_id: str
    actor: str
    action: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class RetrainResult:
    ok: bool
    report_path: str
    message: str = ""
