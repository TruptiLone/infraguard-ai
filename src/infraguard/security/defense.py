"""Self-defending configuration (M11, ADR-023): from "something changed" to "put it back".

M8 notices when a device's configuration drifts from what a person approved. M11 closes the
loop: a high-severity finding starts an agent investigation, and if the crew proposes
``restore_baseline`` and a person approves it, this module works out exactly which paths to
put back. Like a building's door sensor: M8 was the alarm, this is the guard who walks over,
checks the door, and asks the manager before locking it.

The plan is a list of gNMI-style operations (``replace`` a path with its baseline value,
``delete`` a path the baseline did not have). It is recorded as a dry run: nothing is sent to
a device until a write path has been tested against a real network OS (ADR-023).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from infraguard.security import findings as F  # noqa: N812
from infraguard.security.canonical import canonical, identity
from infraguard.security.diff import _show, diff

_SEGMENT = re.compile(r"/([^/\[]+)((?:\[[^\]]+\])?)")
_MISSING = object()


def triggers_defense(kind: str, severity: str) -> bool:
    """Which newly opened findings start an agent investigation on their own."""
    return severity == "high" and kind in (F.UNAPPROVED, F.POLICY, F.AUTH, F.FLEET_AUTH)


def value_at(config: dict[str, Any], path: str) -> Any:
    """The value at a diff path such as ``/system/ntp/servers/server[address=10.0.0.1]``."""
    tree = canonical(config)
    top = max((k for k in tree if path == k or path.startswith(k + "/")), key=len, default=None)
    if top is None:
        return _MISSING
    node: Any = tree[top]
    rest = path[len(top) :]
    for name, selector in _SEGMENT.findall(rest):
        if not isinstance(node, dict) or name not in node:
            return _MISSING
        node = node[name]
        if selector:
            key, _, want = selector[1:-1].partition("=")
            if not isinstance(node, list):
                return _MISSING
            node = next(
                (i for i in node if isinstance(i, dict) and identity(i) == (key, want)), _MISSING
            )
            if node is _MISSING:
                return _MISSING
    return node


@dataclass(frozen=True, slots=True)
class SetOp:
    op: Literal["replace", "delete"]
    path: str
    value: Any = None

    def public(self) -> dict[str, Any]:
        """Safe for the audit log: secret-looking values are redacted."""
        out: dict[str, Any] = {"op": self.op, "path": self.path}
        if self.op == "replace":
            out["value"] = _show(self.path, self.value)
        return out


def restore_plan(baseline: dict[str, Any], current: dict[str, Any]) -> list[SetOp]:
    """Operations that turn ``current`` back into ``baseline``, one per changed path."""
    ops: list[SetOp] = []
    for change in diff(baseline, current):
        if change.kind == "added":
            ops.append(SetOp("delete", change.path))
        else:
            value = value_at(baseline, change.path)
            if value is _MISSING:
                raise ValueError(f"baseline has no value at {change.path}")
            ops.append(SetOp("replace", change.path, value))
    return ops


def apply_plan(current: dict[str, Any], ops: list[SetOp]) -> dict[str, Any]:
    """What ``current`` would look like after ``ops``: lets tests prove a plan is complete."""
    import copy

    tree = copy.deepcopy(canonical(current))
    for op in ops:
        top = max(
            (k for k in tree if op.path == k or op.path.startswith(k + "/")), key=len, default=None
        )
        if top is None:
            if op.op == "replace":
                tree[op.path] = op.value
            continue
        if op.path == top:
            if op.op == "delete":
                del tree[top]
            else:
                tree[top] = op.value
            continue
        segments = _SEGMENT.findall(op.path[len(top) :])
        parent: Any = tree[top]
        for name, selector in segments[:-1]:
            parent = parent.setdefault(name, {})
            if selector:
                key, _, want = selector[1:-1].partition("=")
                parent = next(i for i in parent if identity(i) == (key, want))
        name, selector = segments[-1]
        if selector:
            key, _, want = selector[1:-1].partition("=")
            items = parent.setdefault(name, [])
            items[:] = [i for i in items if identity(i) != (key, want)]
            if op.op == "replace":
                items.append(op.value)
        elif op.op == "delete":
            parent.pop(name, None)
        else:
            parent[name] = op.value
    return canonical(tree)  # type: ignore[no-any-return]
