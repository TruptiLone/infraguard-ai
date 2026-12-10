"""Checks on a proposal, done by code after the model has spoken (ADR-022).

The model proposes; code decides whether the proposal is even allowed to reach a person.
Like a pharmacy system that refuses a prescription for a drug not on the formulary or for a
patient who is not on the ward, whoever wrote it.

1. **Catalogue.** Only a fixed list of actions exists. Most are runbook steps a person does;
   one (``restore_baseline``) has an automated path, and it is a dry run unless enabled.
2. **Grounding.** The target and every device a report names must have appeared in what the
   tools returned or in the evidence the workflow gathered. A name the model made up is
   caught here, not by a reviewer at 3 a.m.
3. **Preconditions.** ``restore_baseline`` needs the configuration checker to have reported a
   change on that same device; ``drain_device`` needs the root-cause report to point at it.

A proposal that fails any check becomes ``investigate`` with the reasons attached: the
person still sees what the model wanted, and why it was not allowed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Action:
    name: str
    description: str
    changes_network: bool
    automated: bool = False  # True: the workflow can carry it out after approval


ACTIONS: dict[str, Action] = {
    a.name: a
    for a in (
        Action("investigate", "no change; a person looks into it with the reports", False),
        Action("check_link", "inspect both ends of a link (cabling, port state, optics)", False),
        Action("replace_optic", "replace the transceiver on the named device's link", True),
        Action("drain_device", "move traffic away from the device before repair", True),
        Action(
            "restore_baseline",
            "put the device's configuration back to its approved baseline",
            True,
            automated=True,
        ),
        Action("rotate_credentials", "rotate the credentials used on or for the device", True),
    )
}


@dataclass
class Checked:
    action: str
    target: str
    rationale: str
    risk: str
    rollback: str
    proposed_action: str  # what the model asked for, kept for the person reviewing
    violations: list[str] = field(default_factory=list)
    ungrounded: dict[str, list[str]] = field(default_factory=dict)  # role -> unknown names

    @property
    def allowed(self) -> bool:
        return not self.violations

    @property
    def automated(self) -> bool:
        return ACTIONS[self.action].automated


def _named(report: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in ("root_device", "peer_device", "target"):
        v = report.get(key)
        if isinstance(v, str) and v:
            names.add(v)
    for item in report.get("observations", []) or []:
        if isinstance(item, dict) and isinstance(item.get("device_id"), str):
            names.add(item["device_id"])
    names.update(d for d in report.get("devices", []) or [] if isinstance(d, str))
    return names


def check(
    proposal: dict[str, Any] | None,
    reports: dict[str, dict[str, Any]],
    known: set[str],
) -> Checked:
    """``known``: every device ID the evidence and the tools showed. ``reports`` by role."""
    p = proposal or {}
    out = Checked(
        action=str(p.get("action", "investigate")),
        target=str(p.get("target", "")),
        rationale=str(p.get("rationale", "")),
        risk=str(p.get("risk", "low")),
        rollback=str(p.get("rollback", "")),
        proposed_action=str(p.get("action", "none")),
    )
    if proposal is None:
        out.violations.append("no proposal was submitted")

    for role, report in reports.items():
        unknown = sorted(_named(report) - known)
        if unknown:
            out.ungrounded[role] = unknown

    if out.action not in ACTIONS:
        out.violations.append(f"action {out.action!r} is not in the catalogue")
    elif out.action != "investigate":
        if out.target not in known:
            out.violations.append(f"target {out.target!r} did not appear in any evidence")
        if ACTIONS[out.action].changes_network and not out.rollback.strip():
            out.violations.append("an action that changes the network needs a rollback")
        cfg = reports.get("config_security_checker", {})
        rc = reports.get("root_cause_investigator", {})
        if out.action == "restore_baseline" and not (
            cfg.get("config_changed") is True and out.target in (cfg.get("devices") or [])
        ):
            out.violations.append(
                "restore_baseline needs the configuration checker to report a change on "
                f"{out.target}"
            )
        if out.action == "drain_device" and rc.get("root_device") != out.target:
            out.violations.append(
                f"drain_device needs the root-cause report to name {out.target} as the root"
            )
        if out.ungrounded:
            out.violations.append("a report named devices that no evidence showed")

    if out.violations:
        out.action = "investigate"
    return out
