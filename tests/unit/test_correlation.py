"""Unit tests for the topology graph, the correlator and the scenario evaluation (M7)."""
# ruff: noqa: S311  (seeded simulation randomness, not security)

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from infraguard.correlation.alerts import alerts_from_transition
from infraguard.correlation.correlator import CorrelationConfig, Correlator
from infraguard.correlation.evaluate import evaluate
from infraguard.correlation.model import Alert, Incident, IncidentState
from infraguard.correlation.scenarios import Fault, generate, symptoms
from infraguard.simulator import build_leaf_spine
from infraguard.topology import FabricGraph
from infraguard.workflows.activities import propose
from infraguard.workflows.contracts import Evidence

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


@pytest.fixture(scope="module")
def lab() -> FabricGraph:
    # spine-01..02, leaf-01..04, host-01..04; leaf-0N Ethernet1 <-> spine-01 Ethernet N
    return FabricGraph.from_topology(build_leaf_spine())


# -- topology -------------------------------------------------------------------------


def test_graph_from_simulator_topology(lab: FabricGraph) -> None:
    assert lab.graph.number_of_nodes() == 10
    assert lab.graph.number_of_edges() == 2 * 4 + 4
    assert lab.role("spine-01") == "spine"
    assert lab.neighbors("host-01") == ["leaf-01"]


def test_peer_and_hops(lab: FabricGraph) -> None:
    assert lab.peer("leaf-01", "Ethernet1") == ("spine-01", "Ethernet1")
    assert lab.peer("spine-01", "Ethernet3") == ("leaf-03", "Ethernet1")
    assert lab.peer("leaf-01", "Ethernet99") is None
    assert lab.hops("host-01", "host-02") == 4
    assert lab.hops("host-01", "nope") is None
    assert lab.within("leaf-01", 1) == {"leaf-01", "spine-01", "spine-02", "host-01"}
    assert lab.within("unknown", 3) == {"unknown"}


def test_most_central_finds_the_device_its_neighbours_point_at(lab: FabricGraph) -> None:
    # spine-01 failed: every leaf reports its port to it down; spine-01 itself goes quiet.
    leaves = [f"leaf-0{i}" for i in range(1, 5)]
    assert lab.most_central(leaves)[0] == "spine-01"
    assert lab.most_central([*leaves, "spine-01"])[0] == "spine-01"


def test_inventory_rejects_unknown_link_endpoints() -> None:
    with pytest.raises(ValueError, match="not in the inventory"):
        FabricGraph.from_inventory(
            {
                "devices": [{"device_id": "a"}],
                "links": [
                    {"a_device": "a", "a_interface": "e1", "b_device": "b", "b_interface": "e1"}
                ],
            }
        )


# -- model ----------------------------------------------------------------------------


def test_alert_and_incident_ids_are_deterministic() -> None:
    a = Alert("leaf-01", at(0), "port_down", "Ethernet1")
    b = Alert("leaf-01", at(0), "port_down", "Ethernet1", detail="different text")
    assert a.alert_id == b.alert_id
    assert a.alert_id != Alert("leaf-01", at(1), "port_down", "Ethernet1").alert_id
    assert Incident.id_for(a) == Incident.id_for(b)
    assert Incident.id_for(a).startswith("inc-")


# -- correlator -----------------------------------------------------------------------


def test_both_ends_of_a_link_become_one_incident(lab: FabricGraph) -> None:
    incs = Correlator(lab).run(
        [
            Alert("leaf-01", at(0), "port_down", "Ethernet1"),
            Alert("spine-01", at(8), "port_down", "Ethernet1"),
        ]
    )
    assert len(incs) == 1
    assert incs[0].devices == {"leaf-01", "spine-01"}


def test_device_down_groups_neighbours_and_unreachable_host(lab: FabricGraph) -> None:
    graph = lab
    rng = random.Random(3)
    alerts = symptoms(graph, Fault("f0", "device_down", "leaf-01", at(0)), rng)
    incs = Correlator(graph).run(alerts)
    assert len(incs) == 1
    assert incs[0].root_device == "leaf-01"
    assert {a.kind for a in incs[0].alerts} == {"device_silent", "port_down", "unreachable"}


def test_unrelated_links_on_the_same_spine_stay_apart(lab: FabricGraph) -> None:
    # Both alerts are one hop from spine-01; the hops mode merges them, links does not.
    alerts = [
        Alert("leaf-01", at(0), "port_down", "Ethernet1"),
        Alert("leaf-02", at(5), "crc_errors", "Ethernet2"),
    ]
    assert len(Correlator(lab).run(alerts)) == 2
    assert len(Correlator(lab, CorrelationConfig(relate="hops")).run(alerts)) == 1
    assert len(Correlator(lab, CorrelationConfig(relate="time")).run(alerts)) == 1


def test_window_and_resolve(lab: FabricGraph) -> None:
    c = Correlator(lab)
    first = c.add(Alert("leaf-01", at(0), "port_down", "Ethernet1"))
    late = c.add(Alert("spine-01", at(121), "port_down", "Ethernet1"))
    assert first is not None
    assert late is not None
    assert first.incident_id != late.incident_id  # outside the 120 s window

    resolved = c.tick(at(121 + 600))
    assert {i.incident_id for i in resolved} == {first.incident_id, late.incident_id}
    assert first.state is IncidentState.RESOLVED
    assert first.resolved_at == at(600)


def test_alert_joining_two_incidents_merges_them_into_the_older(lab: FabricGraph) -> None:
    c = Correlator(lab)
    old = c.add(Alert("leaf-01", at(0), "port_down", "Ethernet1"))  # link leaf-01/spine-01
    young = c.add(Alert("leaf-02", at(10), "port_down", "Ethernet1"))  # link leaf-02/spine-01
    assert old is not None
    assert young is not None
    assert old is not young
    # spine-01 going silent touches both links.
    joined = c.add(Alert("spine-01", at(60), "device_silent"))
    assert joined is old
    assert young.state is IncidentState.MERGED
    assert young.merged_into == old.incident_id
    assert len(old.alerts) == 3
    assert old.root_device == "spine-01"
    assert [i.incident_id for i in c.run([])] == [old.incident_id]


def test_duplicates_are_ignored_and_order_does_not_matter(lab: FabricGraph) -> None:
    sc = generate(lab, hours=2, faults_per_hour=6, noise_per_hour=4, seed=7)
    first = {(i.incident_id, len(i.alerts)) for i in Correlator(lab).run(sc.alerts)}
    shuffled = list(sc.alerts)
    random.Random(1).shuffle(shuffled)
    second = {(i.incident_id, len(i.alerts)) for i in Correlator(lab).run(shuffled + shuffled)}
    assert first == second
    c = Correlator(lab)
    assert c.add(sc.alerts[0]) is not None
    assert c.add(sc.alerts[0]) is None


def test_unknown_relate_mode_is_rejected(lab: FabricGraph) -> None:
    with pytest.raises(ValueError, match="unknown relate mode"):
        Correlator(lab, CorrelationConfig(relate="vibes"))


# -- alerts from health transitions -----------------------------------------------------


def test_alerts_from_transition_parses_reasons() -> None:
    alerts = alerts_from_transition(
        "leaf-01",
        at(0),
        "fault_detected",
        [
            "Ethernet1 went down",
            "Ethernet2 crc_errors rising (12/s)",
            "device cpu_util rising (95%)",
            "rebooted (new boot_id)",
            "no telemetry for 75 s",
        ],
    )
    assert [(a.kind, a.component_id) for a in alerts] == [
        ("port_down", "Ethernet1"),
        ("crc_errors", "Ethernet2"),
        ("cpu_util", None),
        ("rebooted", None),
        ("device_silent", None),
    ]
    assert alerts_from_transition("leaf-01", at(0), "healthy", ["recovered"]) == []
    (fallback,) = alerts_from_transition("leaf-01", at(0), "degraded", ["something odd"])
    assert fallback.kind == "degraded"


# -- evaluation -----------------------------------------------------------------------


def test_evaluate_counts_on_a_hand_built_scenario(lab: FabricGraph) -> None:
    sc = generate(lab, hours=1, faults_per_hour=0, noise_per_hour=0, seed=1)
    faults = [
        Fault("f0", "link_down", "leaf-01", at(0), "spine-01"),
        Fault("f1", "link_down", "leaf-03", at(1000), "spine-02"),
        Fault("n0", "noise", "host-04", at(500)),
    ]
    rng = random.Random(0)
    alerts, cause = [], {}
    for f in faults:
        for a in symptoms(lab, f, rng):
            alerts.append(a)
            cause[a.alert_id] = f.fault_id
    sc = type(sc)(faults, alerts, cause, 1, 10)

    r = evaluate(sc, Correlator(lab).run(alerts))
    assert (r.alerts, r.incidents, r.real_faults) == (5, 3, 2)
    assert (r.missed_faults, r.split_faults, r.mixed_incidents) == (0, 0, 0)
    assert (r.root_correct, r.led_incidents, r.noise_alone) == (2, 2, 1)
    assert r.real_reduction == 2.0

    lumped = Correlator(lab, CorrelationConfig(relate="time", window=timedelta(hours=1)))
    r = evaluate(sc, lumped.run(alerts))
    assert (r.incidents, r.missed_faults, r.mixed_incidents) == (1, 1, 1)


def test_generate_is_reproducible(lab: FabricGraph) -> None:
    a = generate(lab, hours=1, faults_per_hour=5, noise_per_hour=5, seed=42)
    b = generate(lab, hours=1, faults_per_hour=5, noise_per_hour=5, seed=42)
    assert [x.alert_id for x in a.alerts] == [x.alert_id for x in b.alerts]
    assert len(a.faults) == 10
    assert all(a.cause[x.alert_id] in {f.fault_id for f in a.faults} for x in a.alerts)


# -- remediation proposal ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("kinds", "action"),
    [
        ({"device_silent": 1, "port_down": 3}, "drain_device"),
        ({"port_down": 2}, "check_link"),
        ({"crc_errors": 1}, "replace_optic"),
        ({"cpu_high": 1}, "investigate"),
    ],
)
def test_propose(kinds: dict[str, int], action: str) -> None:
    p = propose(Evidence("inc-1", "open", "leaf-01", ["leaf-01"], kinds, {}))
    assert p.action == action
    assert p.target == "leaf-01"
