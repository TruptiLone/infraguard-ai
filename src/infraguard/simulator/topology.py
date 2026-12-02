"""Leaf-spine topology model.

In a leaf-spine (Clos) fabric every leaf connects to every spine, so any two leaves are
two hops apart and losing one spine halves capacity instead of cutting connectivity.
Hosts attach to a single leaf here, so a leaf failure *does* isolate its hosts: that is
the scenario the incident correlator (M7) must group into one incident.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class DeviceRole(StrEnum):
    SPINE = "spine"
    LEAF = "leaf"
    HOST = "host"


@dataclass(frozen=True, slots=True)
class Device:
    device_id: str
    role: DeviceRole
    site_id: str
    interfaces: tuple[str, ...] = ()

    @property
    def has_optics(self) -> bool:
        """Fabric links (spine/leaf) use optical transceivers; host links do not here."""
        return self.role in (DeviceRole.SPINE, DeviceRole.LEAF)


@dataclass(frozen=True, slots=True)
class Link:
    a_device: str
    a_interface: str
    b_device: str
    b_interface: str


@dataclass(frozen=True, slots=True)
class Topology:
    devices: tuple[Device, ...]
    links: tuple[Link, ...]
    _by_id: dict[str, Device] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_id = {d.device_id: d for d in self.devices}
        if len(by_id) != len(self.devices):
            raise ValueError("device IDs must be unique")
        for link in self.links:
            for dev, intf in ((link.a_device, link.a_interface), (link.b_device, link.b_interface)):
                if dev not in by_id or intf not in by_id[dev].interfaces:
                    raise ValueError(f"link endpoint {dev}:{intf} does not exist")
        object.__setattr__(self, "_by_id", by_id)

    def device(self, device_id: str) -> Device:
        return self._by_id[device_id]

    def neighbors(self, device_id: str) -> list[str]:
        """Adjacency lookup; O(links). Fine for a lab, replaced by a graph index in M7."""
        out: list[str] = []
        for link in self.links:
            if link.a_device == device_id:
                out.append(link.b_device)
            elif link.b_device == device_id:
                out.append(link.a_device)
        return sorted(out)


def build_leaf_spine(
    *, spines: int = 2, leaves: int = 4, hosts_per_leaf: int = 1, site_id: str = "dc-east"
) -> Topology:
    """Build a leaf-spine fabric. Defaults give the 10-device M1 lab (2 + 4 + 4)."""
    if spines < 1 or leaves < 1 or hosts_per_leaf < 0:
        raise ValueError("need at least one spine and one leaf")

    spine_ids = [f"spine-{i:02d}" for i in range(1, spines + 1)]
    leaf_ids = [f"leaf-{i:02d}" for i in range(1, leaves + 1)]

    spine_intfs = {s: [f"Ethernet{j}" for j in range(1, leaves + 1)] for s in spine_ids}
    leaf_intfs = {
        leaf: [f"Ethernet{j}" for j in range(1, spines + hosts_per_leaf + 1)] for leaf in leaf_ids
    }

    links: list[Link] = []
    hosts: list[Device] = []
    for li, leaf in enumerate(leaf_ids):
        for si, spine in enumerate(spine_ids):
            # leaf uplink Ethernet{si+1} <-> spine downlink Ethernet{li+1}
            links.append(Link(leaf, f"Ethernet{si + 1}", spine, f"Ethernet{li + 1}"))
        for h in range(hosts_per_leaf):
            host_id = f"host-{li * hosts_per_leaf + h + 1:02d}"
            hosts.append(Device(host_id, DeviceRole.HOST, site_id, ("eth0",)))
            links.append(Link(leaf, f"Ethernet{spines + h + 1}", host_id, "eth0"))

    devices = (
        [Device(s, DeviceRole.SPINE, site_id, tuple(spine_intfs[s])) for s in spine_ids]
        + [Device(lf, DeviceRole.LEAF, site_id, tuple(leaf_intfs[lf])) for lf in leaf_ids]
        + hosts
    )
    return Topology(tuple(devices), tuple(links))
