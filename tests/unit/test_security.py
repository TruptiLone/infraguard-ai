"""Unit tests for canonical configuration, diffs, policy rules and bursts (M8)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

from infraguard.gnmi.labdevice import baseline_config
from infraguard.security.canonical import canonical, config_hash
from infraguard.security.diff import REDACTED, diff
from infraguard.security.findings import Finding, burst
from infraguard.security.policy import Outcome, evaluate


def snapshot(cfg: dict) -> dict:
    """What the service stores: Get results keyed by path, as the lab device returns them."""
    return {
        "/system": cfg["openconfig-system:system"],
        "/interfaces": cfg["openconfig-interfaces:interfaces"],
    }


BASE = snapshot(baseline_config("leaf-01", ["Ethernet1", "Ethernet2"]))


def test_hash_ignores_prefixes_list_order_and_state() -> None:
    other = copy.deepcopy(BASE)
    other["/interfaces"]["interface"].reverse()
    other["/system"]["state"] = {"current-datetime": "a different time"}
    other["/system"] = {f"openconfig-system:{k}": v for k, v in other["/system"].items()}
    assert config_hash(other) == config_hash(BASE)
    assert "state" not in canonical(BASE)["/system"]


def test_hash_keeps_order_of_plain_lists_and_detects_changes() -> None:
    swapped = copy.deepcopy(BASE)
    methods = swapped["/system"]["aaa"]["authentication"]["config"]["authentication-method"]
    methods.reverse()  # LOCAL first, then TACACS: a different policy
    assert config_hash(swapped) != config_hash(BASE)
    assert len(config_hash(BASE)) == 64


def test_diff_names_paths_and_redacts_secrets() -> None:
    new = copy.deepcopy(BASE)
    new["/system"]["telnet-server"]["config"]["enable"] = True
    users = new["/system"]["aaa"]["authentication"]["users"]["user"]
    users[0]["config"]["password-hashed"] = "$6$new$hash"
    users.append({"username": "backdoor", "config": {"password-hashed": "$6$x$y"}})
    new["/interfaces"]["interface"] = new["/interfaces"]["interface"][:1]

    changes = {(c.path, c.kind): c for c in diff(BASE, new)}
    telnet = changes[("/system/telnet-server/config/enable", "changed")]
    assert (telnet.old, telnet.new) == (False, True)
    pw = changes[
        ("/system/aaa/authentication/users/user[username=admin]/config/password-hashed", "changed")
    ]
    assert (pw.old, pw.new) == (REDACTED, REDACTED)
    added = changes[("/system/aaa/authentication/users/user[username=backdoor]", "added")]
    assert added.new["config"]["password-hashed"] == REDACTED
    assert ("/interfaces/interface[name=Ethernet2]", "removed") in changes
    assert diff(BASE, copy.deepcopy(BASE)) == []


def test_policy_baseline_passes_every_rule() -> None:
    assert {r.rule: r.outcome for r in evaluate(BASE)} == {
        "telnet_enabled": Outcome.PASS,
        "ssh_weak": Outcome.PASS,
        "grpc_plaintext": Outcome.PASS,
        "ntp_missing": Outcome.PASS,
        "remote_logging_missing": Outcome.PASS,
        "local_auth_only": Outcome.PASS,
    }


def test_policy_violations() -> None:
    bad = copy.deepcopy(BASE)
    s = bad["/system"]
    s["telnet-server"]["config"]["enable"] = True
    s["ssh-server"]["config"]["protocol-version"] = "V1_V2"
    s["grpc-servers"]["grpc-server"][0]["config"]["transport-security"] = False
    s["ntp"]["servers"]["server"] = []
    del s["logging"]["remote-servers"]
    s["aaa"]["authentication"]["config"]["authentication-method"] = ["LOCAL"]
    results = {r.rule: r for r in evaluate(bad)}
    assert all(r.outcome is Outcome.VIOLATION for r in results.values())
    assert results["grpc_plaintext"].summary.endswith("mgmt")
    assert results["telnet_enabled"].severity == "high"


def test_policy_unknown_when_the_model_does_not_match() -> None:
    srl_native = {"/system": {"name": {"host-name": "leaf-01"}}, "/interface": []}
    assert {r.outcome for r in evaluate(srl_native)} == {Outcome.UNKNOWN}
    assert {r.outcome for r in evaluate({})} == {Outcome.UNKNOWN}
    # Native models are not read as OpenConfig, even where a key name matches.
    assert {r.outcome for r in evaluate(BASE, model="srl-native")} == {Outcome.UNKNOWN}


def test_finding_ids_are_stable_per_device_kind_and_rule() -> None:
    a = Finding("leaf-01", "policy_violation", "telnet_enabled", "high", "x")
    b = Finding("leaf-01", "policy_violation", "telnet_enabled", "high", "y", {"n": 1})
    c = Finding("leaf-02", "policy_violation", "telnet_enabled", "high", "x")
    assert a.finding_id == b.finding_id != c.finding_id


def test_burst() -> None:
    t0 = datetime(2026, 12, 3, tzinfo=UTC)
    m = timedelta(minutes=1)
    times = [t0, t0 + 30 * m, t0 + 31 * m, t0 + 33 * m, t0 + 90 * m]
    assert burst(times, 3, 5 * m) == [t0 + 30 * m, t0 + 31 * m, t0 + 33 * m]
    assert burst(times, 4, 5 * m) == []
    assert burst([], 1, m) == []
