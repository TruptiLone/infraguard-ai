"""Turn health-state transitions (M4) into alerts for the correlator.

The health service stores every transition with human-readable reasons. Each reason that
signals a problem becomes one alert; the reason text is parsed back into a kind and a port:

* ``"Ethernet1 went down"``                  -> ``port_down`` on Ethernet1
* ``"Ethernet1 crc_errors rising (12/s)"``   -> ``crc_errors`` on Ethernet1
* ``"rebooted (new boot_id)"``               -> ``rebooted``
* ``"no telemetry for 75 s"``                -> ``device_silent``
"""

from __future__ import annotations

import re
from datetime import datetime

from infraguard.correlation.model import Alert

_DOWN = re.compile(r"^(?P<port>\S+) went down$")
_RISING = re.compile(r"^(?P<port>\S+) (?P<metric>\S+) rising \(")
PROBLEM_STATES = frozenset({"degraded", "fault_detected", "unknown"})


def alerts_from_transition(
    device_id: str, at: datetime, to_state: str, reasons: list[str]
) -> list[Alert]:
    if to_state not in PROBLEM_STATES:
        return []
    out: list[Alert] = []
    for reason in reasons:
        if m := _DOWN.match(reason):
            out.append(Alert(device_id, at, "port_down", m["port"], reason))
        elif m := _RISING.match(reason):
            port = None if m["port"] == "device" else m["port"]
            out.append(Alert(device_id, at, m["metric"], port, reason))
        elif reason.startswith("rebooted"):
            out.append(Alert(device_id, at, "rebooted", None, reason))
        elif reason.startswith("no telemetry"):
            out.append(Alert(device_id, at, "device_silent", None, reason))
    if not out:  # a problem state with no reason we understand still deserves an alert
        out.append(Alert(device_id, at, to_state, None, "; ".join(reasons)))
    return out
