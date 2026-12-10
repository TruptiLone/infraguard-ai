"""Self-defending configuration: restore plans that provably undo drift (M11, ADR-023)."""

from __future__ import annotations

import copy

import pytest

from infraguard.gnmi.labdevice import baseline_config
from infraguard.security import findings as F  # noqa: N812
from infraguard.security.canonical import canonical
from infraguard.security.defense import apply_plan, restore_plan, triggers_defense, value_at
from infraguard.security.diff import REDACTED


def snapshot(cfg: dict) -> dict:
    return {
        "/system": cfg["openconfig-system:system"],
        "/interfaces": cfg["openconfig-interfaces:interfaces"],
    }


BASE = snapshot(baseline_config("leaf-01", ["Ethernet1", "Ethernet2"]))


def drifted() -> dict:
    """An attacker's afternoon: telnet on, a backdoor user, a password changed, a port gone."""
    new = copy.deepcopy(BASE)
    new["/system"]["telnet-server"]["config"]["enable"] = True
    users = new["/system"]["aaa"]["authentication"]["users"]["user"]
    users[0]["config"]["password-hashed"] = "$6$new$hash"
    users.append({"username": "backdoor", "config": {"password-hashed": "$6$x$y"}})
    new["/interfaces"]["interface"] = new["/interfaces"]["interface"][:1]
    return new


def test_restore_plan_turns_the_drifted_config_back_into_the_baseline() -> None:
    current = drifted()
    plan = restore_plan(BASE, current)
    ops = {(o.op, o.path) for o in plan}
    assert ("replace", "/system/telnet-server/config/enable") in ops
    assert ("delete", "/system/aaa/authentication/users/user[username=backdoor]") in ops
    assert ("replace", "/interfaces/interface[name=Ethernet2]") in ops
    assert apply_plan(current, plan) == canonical(BASE)


def test_no_drift_means_an_empty_plan() -> None:
    assert restore_plan(BASE, copy.deepcopy(BASE)) == []


def test_public_plan_redacts_secrets_but_keeps_ordinary_values() -> None:
    public = {o.path: o.public() for o in restore_plan(BASE, drifted())}
    pw = public["/system/aaa/authentication/users/user[username=admin]/config/password-hashed"]
    assert pw["value"] == REDACTED
    assert public["/system/telnet-server/config/enable"]["value"] is False
    assert "value" not in public["/system/aaa/authentication/users/user[username=backdoor]"]


def test_value_at_reads_keyed_list_items() -> None:
    item = value_at(BASE, "/interfaces/interface[name=Ethernet2]")
    assert isinstance(item, dict)
    assert item["name"] == "Ethernet2"


@pytest.mark.parametrize(
    ("kind", "severity", "expected"),
    [
        (F.UNAPPROVED, "high", True),
        (F.POLICY, "high", True),
        (F.POLICY, "medium", False),
        (F.AUTH, "high", True),
        (F.NO_BASELINE, "info", False),
        (F.STALE, "medium", False),
    ],
)
def test_which_findings_start_an_investigation(kind: str, severity: str, expected: bool) -> None:
    assert triggers_defense(kind, severity) is expected
