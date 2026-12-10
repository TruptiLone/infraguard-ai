"""Unit tests for gNMI paths, mapping, targets and backoff (M8)."""

from __future__ import annotations

import json
import random
import statistics
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pygnmi.spec.v080 import gnmi_pb2

from infraguard.gnmi.mapping import OPENCONFIG, SRL_NATIVE, Mapper, decode, leaves, up_down
from infraguard.gnmi.paths import Elem, from_proto, is_under, match, parse, to_proto, to_text
from infraguard.gnmi.target import Backoff, load_targets

NOW = datetime(2026, 12, 3, tzinfo=UTC)


# -- paths ----------------------------------------------------------------------------


def test_parse_keeps_slashes_inside_keys_and_strips_modules() -> None:
    p = parse("/openconfig-interfaces:interfaces/interface[name=ethernet-1/1]/state")
    assert p == (
        Elem("interfaces"),
        Elem("interface", (("name", "ethernet-1/1"),)),
        Elem("state"),
    )
    assert to_text(p) == "/interfaces/interface[name=ethernet-1/1]/state"
    assert from_proto(to_proto(p)) == p
    assert parse("/") == ()


def test_parse_sorts_multiple_keys() -> None:
    (e,) = parse("/a[z=1][b=2]")
    assert e.keys == (("b", "2"), ("z", "1"))


@pytest.mark.parametrize("bad", ["/a[b", "/a[=x]", "/a[x]", "/[k=v]"])
def test_parse_rejects_bad_paths(bad: str) -> None:
    with pytest.raises(ValueError, match=r"key|unclosed"):
        parse(bad)


def test_match_captures_wildcards_and_prefix_matching() -> None:
    pattern = parse("/interfaces/interface[name=*]/state/oper-status")
    path = parse("/interfaces/interface[name=Ethernet7]/state/oper-status")
    assert match(pattern, path) == {"name": "Ethernet7"}
    assert match(pattern, parse("/interfaces/interface[name=E1]/state")) is None
    assert match(parse("/a[k=1]"), parse("/a[k=2]")) is None
    assert is_under(parse("/interfaces/interface[name=*]"), path)
    assert not is_under(parse("/system"), path)


def test_from_proto_joins_prefix_and_supports_old_string_elements() -> None:
    prefix = to_proto(parse("/interfaces/interface[name=E1]"))
    assert from_proto(prefix, to_proto(parse("/state/oper-status"))) == parse(
        "/interfaces/interface[name=E1]/state/oper-status"
    )
    old = gnmi_pb2.Path(element=["system", "state"])
    assert from_proto(old) == parse("/system/state")


# -- mapping --------------------------------------------------------------------------


def _ietf(value: object) -> gnmi_pb2.TypedValue:
    return gnmi_pb2.TypedValue(json_ietf_val=json.dumps(value).encode())


def _notification(ts_ns: int, updates: list[tuple[str, gnmi_pb2.TypedValue]], prefix: str = "/"):
    return gnmi_pb2.Notification(
        timestamp=ts_ns,
        prefix=to_proto(parse(prefix)),
        update=[gnmi_pb2.Update(path=to_proto(parse(p)), val=v) for p, v in updates],
    )


def test_decode_typed_values() -> None:
    assert decode(gnmi_pb2.TypedValue(uint_val=7)) == 7
    assert decode(gnmi_pb2.TypedValue(string_val="UP")) == "UP"
    assert decode(_ietf({"in-octets": "12"})) == {"in-octets": "12"}
    assert (
        decode(gnmi_pb2.TypedValue(decimal_val=gnmi_pb2.Decimal64(digits=1234, precision=2)))
        == 12.34
    )
    assert decode(gnmi_pb2.TypedValue()) is None


def test_mapper_openconfig_counters_status_and_boot() -> None:
    m = Mapper(OPENCONFIG, "leaf-01", "lab")
    n = _notification(
        1_796_000_000_000_000_000,
        [
            ("/system/state/boot-time", _ietf("1795999000000000000")),
            ("/interfaces/interface[name=Ethernet1]/state/counters/in-octets", _ietf("123456")),
            ("/interfaces/interface[name=Ethernet1]/state/oper-status", _ietf("DOWN")),
            ("/interfaces/interface[name=Ethernet1]/state/counters/in-unknown-protos", _ietf("0")),
            (
                "/components/component[name=CPU0]/cpu/utilization/state/instant",
                gnmi_pb2.TypedValue(uint_val=31),
            ),
        ],
    )
    events = {e.metric_name: e for e in m.notification(n, NOW)}
    assert set(events) == {"interface_in_octets", "interface_oper_up", "cpu_utilization"}
    octets = events["interface_in_octets"]
    assert (octets.value, octets.component_id, octets.unit) == (123456.0, "Ethernet1", "bytes")
    assert octets.boot_id == "leaf-01-1795999000000000000"
    assert octets.event_time == datetime.fromtimestamp(1_796_000_000, UTC)
    assert octets.source == "gnmi"
    assert events["interface_oper_up"].value == 0.0
    assert events["cpu_utilization"].component_id is None
    assert sum(m.unknown.values()) == 1


def test_mapper_flattens_json_containers_and_uses_receive_time_without_timestamp() -> None:
    m = Mapper(OPENCONFIG, "spine-01", "lab")
    n = _notification(
        0,
        [("/state/counters", _ietf({"openconfig-interfaces:in-octets": "5", "out-octets": "6"}))],
        prefix="/interfaces/interface[name=Ethernet2]",
    )
    events = m.notification(n, NOW)
    assert sorted((e.metric_name, e.value) for e in events) == [
        ("interface_in_octets", 5.0),
        ("interface_out_octets", 6.0),
    ]
    assert all(e.event_time == NOW for e in events)


def test_mapper_srl_native_paths() -> None:
    m = Mapper(SRL_NATIVE, "leaf-01", "lab")
    n = _notification(
        1,
        [
            ("/interface[name=ethernet-1/1]/statistics/in-octets", _ietf("10")),
            ("/interface[name=ethernet-1/1]/oper-state", _ietf("up")),
        ],
    )
    events = {e.metric_name: e for e in m.notification(n, NOW)}
    assert events["interface_in_octets"].component_id == "ethernet-1/1"
    assert events["interface_oper_up"].value == 1.0


def test_mapper_counts_values_it_cannot_use() -> None:
    m = Mapper(OPENCONFIG, "leaf-01", "lab")
    n = _notification(
        1,
        [
            ("/interfaces/interface[name=E1]/state/counters/in-octets", _ietf("not a number")),
            ("/interfaces/interface[name=E1]/state/counters/in-errors", _ietf("-3")),
        ],
    )
    assert m.notification(n, NOW) == []
    assert m.invalid == 2  # unparseable, and a negative counter the schema refuses


def test_leaves_and_up_down() -> None:
    assert list(leaves((), {"a": {"b": 1}, "c": [1, 2]})) == [((Elem("a"), Elem("b")), 1)]
    assert up_down("LOWER_LAYER_DOWN") == 0.0
    assert up_down(3) is None


# -- targets and backoff --------------------------------------------------------------


def test_load_targets(tmp_path: Path) -> None:
    f = tmp_path / "t.json"
    f.write_text(
        json.dumps(
            {
                "defaults": {"password_env": "PW", "profile": "srl-native", "tls": "skip-verify"},
                "targets": [{"device_id": "leaf-01", "address": "clab-leaf-01:57400"}],
            }
        )
    )
    (t,) = load_targets(f, env={"PW": "s3cret"})
    assert t.password.get_secret_value() == "s3cret"
    assert "s3cret" not in repr(t)
    assert t.profile is SRL_NATIVE
    assert t.host_port == ("clab-leaf-01", 57400)


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ({"device_id": "a", "address": "x:1", "password": "inline"}, "environment variable"),
        ({"device_id": "a", "address": "x:1", "profile": "junos"}, "unknown profile"),
        ({"device_id": "a", "address": "x:1", "tls": "maybe"}, "unknown tls"),
    ],
)
def test_load_targets_rejects(tmp_path: Path, target: dict[str, str], error: str) -> None:
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"targets": [target]}))
    with pytest.raises(ValueError, match=error):
        load_targets(f, env={})


def test_load_targets_rejects_duplicates(tmp_path: Path) -> None:
    f = tmp_path / "t.json"
    t = {"device_id": "a", "address": "x:1"}
    f.write_text(json.dumps({"targets": [t, t]}))
    with pytest.raises(ValueError, match="duplicate"):
        load_targets(f, env={})


def test_backoff_full_jitter_doubles_to_the_cap_and_resets() -> None:
    b = Backoff(base=1, cap=8, rng=random.Random(1))  # noqa: S311
    ceilings = []
    for _ in range(6):
        delay = b.next()
        ceilings.append(b.ceiling())
        assert 0 <= delay <= b.ceiling()
    assert ceilings == [1, 2, 4, 8, 8, 8]
    b.reset()
    assert b.next() <= 1


def test_backoff_spreads_retries() -> None:
    # 100 collectors losing the same device at once should not come back in lockstep.
    # On the 4th failure each waits uniformly in [0, 8] s, so the retries spread over seconds.
    def fourth(seed: int) -> float:
        b = Backoff(base=1, cap=60, rng=random.Random(seed))  # noqa: S311
        return [b.next() for _ in range(4)][-1]

    delays = [fourth(i) for i in range(100)]
    assert max(delays) <= 8
    assert statistics.pstdev(delays) > 1.5  # uniform [0, 8] has a standard deviation of 2.3
    with pytest.raises(ValueError, match="base"):
        Backoff(base=0)
