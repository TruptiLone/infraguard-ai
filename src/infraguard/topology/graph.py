"""The fabric as a NetworkX graph: devices are nodes, physical links are edges.

The inventory is the source of truth for what *should* be connected (ADR-014). It comes from
a JSON file (``{"devices": [{"device_id", "role", "site_id"}], "links": [{"a_device",
"a_interface", "b_device", "b_interface"}]}``) or from the simulator's topology, and later
(M8) from LLDP data collected over gNMI.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import networkx as nx

from infraguard.simulator.topology import Topology


class FabricGraph:
    def __init__(self, graph: nx.Graph[str]) -> None:
        self.graph = graph

    # -- construction -----------------------------------------------------------------

    @classmethod
    def from_inventory(cls, inventory: dict[str, Any]) -> FabricGraph:
        g: nx.Graph[str] = nx.Graph()
        for d in inventory["devices"]:
            g.add_node(d["device_id"], role=d.get("role", "unknown"), site_id=d.get("site_id"))
        for link in inventory["links"]:
            a, b = link["a_device"], link["b_device"]
            for dev in (a, b):
                if dev not in g:
                    raise ValueError(f"link endpoint {dev} is not in the inventory")
            g.add_edge(a, b, ports={a: link["a_interface"], b: link["b_interface"]})
        return cls(g)

    @classmethod
    def from_file(cls, path: Path) -> FabricGraph:
        return cls.from_inventory(json.loads(path.read_text()))

    @classmethod
    def from_topology(cls, topology: Topology) -> FabricGraph:
        return cls.from_inventory(
            {
                "devices": [
                    {"device_id": d.device_id, "role": str(d.role), "site_id": d.site_id}
                    for d in topology.devices
                ],
                "links": [
                    {
                        "a_device": lk.a_device,
                        "a_interface": lk.a_interface,
                        "b_device": lk.b_device,
                        "b_interface": lk.b_interface,
                    }
                    for lk in topology.links
                ],
            }
        )

    # -- queries ----------------------------------------------------------------------

    def __contains__(self, device_id: object) -> bool:
        return device_id in self.graph

    def role(self, device_id: str) -> str:
        return str(self.graph.nodes[device_id].get("role", "unknown"))

    def neighbors(self, device_id: str) -> list[str]:
        return sorted(self.graph.neighbors(device_id))

    def peer(self, device_id: str, interface: str) -> tuple[str, str] | None:
        """The (device, interface) at the other end of a port, if the inventory knows it."""
        for nbr in self.graph.neighbors(device_id):
            ports = self.graph.edges[device_id, nbr]["ports"]
            if ports.get(device_id) == interface:
                return nbr, ports[nbr]
        return None

    def hops(self, a: str, b: str) -> int | None:
        """Shortest path length, or ``None`` if either device is unknown or unreachable."""
        if a not in self.graph or b not in self.graph:
            return None
        try:
            return int(nx.shortest_path_length(self.graph, a, b))
        except nx.NetworkXNoPath:
            return None

    def within(self, device_id: str, max_hops: int) -> set[str]:
        """Every device at most ``max_hops`` away (BFS), including the device itself."""
        if device_id not in self.graph:
            return {device_id}
        return set(nx.single_source_shortest_path_length(self.graph, device_id, cutoff=max_hops))

    def most_central(self, devices: Iterable[str]) -> list[str]:
        """Devices ordered by total hop distance to all ``devices`` (smallest first).

        Candidates are the devices themselves plus their direct neighbours, so a silent
        device's neighbour is never preferred over the device when the device is closer to
        everything that alerted.
        """
        targets = [d for d in devices if d in self.graph]
        candidates = set(targets)
        for d in targets:
            candidates.update(self.graph.neighbors(d))
        if not candidates:
            return sorted(set(devices))
        cost: dict[str, int] = {}
        for c in candidates:
            dist = nx.single_source_shortest_path_length(self.graph, c)
            cost[c] = sum(dist.get(t, len(self.graph)) for t in targets)
        return sorted(cost, key=lambda c: (cost[c], c))
