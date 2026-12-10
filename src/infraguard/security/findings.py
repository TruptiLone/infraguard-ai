"""Findings: one row per (device, kind, rule), opened and resolved as evidence changes."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

POLICY = "policy_violation"
UNAPPROVED = "unapproved_change"
NO_BASELINE = "no_baseline"
UNREACHABLE = "config_unreachable"
STALE = "stale_telemetry"
AUTH = "collector_auth_rejected"
FLEET_AUTH = "fleet_credential_rejections"

CONFIG_KINDS = frozenset({POLICY, UNAPPROVED, NO_BASELINE, UNREACHABLE})
COLLECTOR_KINDS = frozenset({STALE, AUTH})


@dataclass(frozen=True, slots=True)
class Finding:
    device_id: str
    kind: str
    rule: str
    severity: str
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def finding_id(self) -> str:
        """Stable across cycles: the same problem on the same device is one finding."""
        key = f"{self.device_id}|{self.kind}|{self.rule}"
        return "sec-" + hashlib.sha256(key.encode()).hexdigest()[:16]


def burst(times: Iterable[datetime], threshold: int, window: timedelta) -> list[datetime]:
    """The largest set of ``times`` that fit in one ``window``, if it reaches ``threshold``.

    Used for credential rejections across the fleet: one device rejecting us is a typo or a
    local account change; five within minutes is a rotated secret or an account lockout.
    """
    ts = sorted(times)
    best: list[datetime] = []
    lo = 0
    for hi in range(len(ts)):
        while ts[hi] - ts[lo] > window:
            lo += 1
        if hi - lo + 1 > len(best):
            best = ts[lo : hi + 1]
    return best if len(best) >= threshold else []
