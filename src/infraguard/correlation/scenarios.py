"""Scripted faults and the alerts they cause, for measuring the correlator (ADR-014).

Each fault produces the symptoms an operator would see from the M4 health rules, with delays
drawn from what M4/M5 measured (ports seen down within one or two 10 s evaluations; silent
devices only after the 60 s heartbeat timeout):

* ``device_down``: the device goes silent; every neighbour reports its port to it down; a
  host attached only to that device becomes unreachable.
* ``link_down``: both ends of one link report the port down.
* ``optic_degraded``: the receiving end of a link reports CRC errors; the sending end does
  too half of the time.
* ``noise``: one unrelated alert on a random device (a CPU spike, a CRC blip). It should stay
  an incident of its own.

The ground truth (which fault caused which alert) is kept beside the alerts and never shown
to the correlator.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from infraguard.correlation.model import Alert
from infraguard.topology.graph import FabricGraph


@dataclass(frozen=True, slots=True)
class Fault:
    fault_id: str
    kind: str
    device_id: str  # the failed device, or one end of the failed link
    start: datetime
    peer_id: str | None = None  # the other end, for link faults

    @property
    def is_noise(self) -> bool:
        return self.kind == "noise"


def _s(rng: random.Random, lo: float, hi: float) -> timedelta:
    return timedelta(seconds=rng.uniform(lo, hi))


def symptoms(graph: FabricGraph, fault: Fault, rng: random.Random) -> list[Alert]:
    t, d = fault.start, fault.device_id
    out: list[Alert] = []
    if fault.kind in ("link_down", "optic_degraded") and fault.peer_id is None:
        raise ValueError(f"{fault.kind} needs a peer_id")
    if fault.kind == "device_down":
        out.append(Alert(d, t + _s(rng, 60, 70), "device_silent"))
        for nbr in graph.neighbors(d):
            port = graph.graph.edges[d, nbr]["ports"][nbr]
            if graph.graph.degree(nbr) == 1:
                out.append(Alert(nbr, t + _s(rng, 30, 70), "unreachable"))
            else:
                out.append(Alert(nbr, t + _s(rng, 0, 20), "port_down", port))
    elif fault.kind == "link_down":
        ports = graph.graph.edges[d, fault.peer_id]["ports"]
        for end in (d, str(fault.peer_id)):
            out.append(Alert(end, t + _s(rng, 0, 20), "port_down", ports[end]))
    elif fault.kind == "optic_degraded":
        ports = graph.graph.edges[d, fault.peer_id]["ports"]
        rx = str(fault.peer_id)
        out.append(Alert(rx, t + _s(rng, 10, 60), "crc_errors", ports[rx]))
        if rng.random() < 0.5:
            out.append(Alert(d, t + _s(rng, 10, 90), "crc_errors", ports[d]))
    elif fault.kind == "noise":
        out.append(Alert(d, t, rng.choice(["cpu_high", "crc_errors"])))
    else:
        raise ValueError(f"unknown fault kind {fault.kind}")
    return out


@dataclass(frozen=True, slots=True)
class Scenario:
    faults: list[Fault]
    alerts: list[Alert]
    cause: dict[str, str]  # alert_id -> fault_id (ground truth)
    hours: float
    devices: int


def generate(
    graph: FabricGraph,
    *,
    hours: float,
    faults_per_hour: float,
    noise_per_hour: float,
    seed: int,
    start: datetime | None = None,
) -> Scenario:
    """Faults at uniformly random times over ``hours``; counts are fixed by the rates."""
    rng = random.Random(seed)  # noqa: S311 - simulation, not security
    begin = start or datetime(2026, 1, 1, tzinfo=UTC)
    span = hours * 3600
    fabric = sorted(n for n in graph.graph.nodes if graph.role(n) in ("spine", "leaf"))
    links = sorted(
        (a, b) if a < b else (b, a) for a, b in graph.graph.edges if a in fabric and b in fabric
    )
    everything = sorted(graph.graph.nodes)
    faults: list[Fault] = []
    for i in range(round(faults_per_hour * hours)):
        at = begin + timedelta(seconds=rng.uniform(0, span))
        kind = rng.choice(["device_down", "link_down", "optic_degraded"])
        if kind == "device_down":
            faults.append(Fault(f"f{i}", kind, rng.choice(fabric), at))
        else:
            a, b = rng.choice(links)
            faults.append(Fault(f"f{i}", kind, a, at, b))
    for j in range(round(noise_per_hour * hours)):
        at = begin + timedelta(seconds=rng.uniform(0, span))
        faults.append(Fault(f"n{j}", "noise", rng.choice(everything), at))

    alerts: list[Alert] = []
    cause: dict[str, str] = {}
    for f in faults:
        for a in symptoms(graph, f, rng):
            if a.alert_id not in cause:
                alerts.append(a)
                cause[a.alert_id] = f.fault_id
    return Scenario(faults, alerts, cause, hours, graph.graph.number_of_nodes())
