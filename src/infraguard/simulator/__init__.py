"""Seeded, reproducible network fleet simulator.

The simulator produces two separate outputs:

* ``TelemetryEvent`` objects: what a collector would see (model inputs).
* ``GroundTruth`` records: what actually happened (labels for evaluation only).

Keeping them separate prevents label leakage into features.
"""

from infraguard.simulator.engine import Simulator
from infraguard.simulator.scenarios import FaultKind, GroundTruth, Scenario
from infraguard.simulator.topology import Device, DeviceRole, Link, Topology, build_leaf_spine

__all__ = [
    "Device",
    "DeviceRole",
    "FaultKind",
    "GroundTruth",
    "Link",
    "Scenario",
    "Simulator",
    "Topology",
    "build_leaf_spine",
]
