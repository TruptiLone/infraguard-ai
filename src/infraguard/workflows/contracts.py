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


# --- M11 agent investigations (ADR-021) ---------------------------------------------------


@dataclass
class AgentInput:
    subject_kind: str  # "incident" | "finding"
    subject_id: str
    settle_s: int = 120  # incidents only: let correlation settle first, as in M7
    approval_timeout_s: int = 4 * 3600
    verify_after_s: int = 300


@dataclass
class Subject:
    """What the platform already knows, gathered by code before any agent runs."""

    kind: str
    id: str
    state: str  # open | resolved | merged | missing
    devices: list[str] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    health: dict[str, str] = field(default_factory=dict)


@dataclass
class SpecialistInput:
    run_id: str
    role: str
    subject: Subject


@dataclass
class SpecialistResult:
    role: str
    status: str  # submitted | no_report | budget_exceeded | refused | model_error | unavailable
    report: dict[str, Any] | None = None
    observed: list[str] = field(default_factory=list)
    tokens: int = 0
    tool_calls: int = 0
    refused_tools: list[str] = field(default_factory=list)
    error: str = ""


@dataclass
class ProposeInput:
    run_id: str
    subject: Subject
    results: list[SpecialistResult]


@dataclass
class CrewProposal:
    subject_kind: str
    subject_id: str
    action: str
    target: str
    rationale: str
    risk: str = "low"
    rollback: str = ""
    proposed_action: str = ""
    source: str = "agents"  # agents | rules (fallback when the agents could not run)
    automated: bool = False
    violations: list[str] = field(default_factory=list)
    ungrounded: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class AgentAuditEntry:
    run_id: str
    actor: str
    action: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecuteInput:
    run_id: str
    proposal: CrewProposal
    approver: str
