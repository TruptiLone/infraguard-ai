"""Group alerts into incidents by topology and time.

An alert joins an open incident if it is *related* to an alert already in that incident and
arrives no later than ``window`` after the incident's latest alert. If one alert relates to
two open incidents, they are one problem after all: the younger is merged into the older. An
incident with no new alert for ``resolve_after`` is resolved.

What "related" means is the interesting part, and there are three modes (ADR-014):

* ``links`` (default): each alert touches a set of *links* in the inventory. A port alert
  touches the link that port belongs to; a silent or unreachable device touches all its
  links; any other device-level alert touches only its device. Two alerts are related if
  they touch a common link (or are device-level alerts on the same device).
* ``hops``: related if the devices are within ``max_hops`` of each other (a BFS radius).
  Simple, but in a leaf-spine fabric every leaf is one hop from every spine, so under load
  unrelated faults chain together. Kept as a measured baseline.
* ``time``: related if close in time, ignoring topology. A baseline only.

Time is the alerts' own time (a data clock), so replaying the same alerts in the same order
always produces the same incidents, with the same IDs.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from infraguard.correlation.model import Alert, Incident, IncidentState
from infraguard.topology.graph import FabricGraph


@dataclass(frozen=True, slots=True)
class CorrelationConfig:
    window: timedelta = timedelta(seconds=120)
    max_hops: int = 1  # only for relate="hops"
    resolve_after: timedelta = timedelta(minutes=10)
    relate: str = "links"  # "links" | "hops" | "time"


_LOSS_KINDS = frozenset({"device_silent", "unreachable"})


class Correlator:
    def __init__(self, graph: FabricGraph, cfg: CorrelationConfig = CorrelationConfig()) -> None:
        self.graph = graph
        self.cfg = cfg
        if cfg.relate not in ("links", "hops", "time"):
            raise ValueError(f"unknown relate mode {cfg.relate!r}")
        self.incidents: dict[str, Incident] = {}
        self._seen: set[str] = set()
        self._tokens: dict[str, set[tuple[str, ...]]] = {}  # incident_id -> touched things

    def footprint(self, alert: Alert) -> set[tuple[str, ...]]:
        """What an alert touches, as hashable tokens (see the module docstring)."""
        if self.cfg.relate == "time":
            return {("any",)}
        if self.cfg.relate == "hops":
            return {("dev", d) for d in self.graph.within(alert.device_id, self.cfg.max_hops)}
        d = alert.device_id
        if alert.kind in _LOSS_KINDS and d in self.graph:
            return {("dev", d)} | {_link(d, n) for n in self.graph.neighbors(d)}
        if alert.component_id is not None:
            peer = self.graph.peer(d, alert.component_id) if d in self.graph else None
            if peer is not None:
                return {_link(d, peer[0])}
            return {("port", d, alert.component_id)}
        return {("dev", d)}

    @property
    def open_incidents(self) -> list[Incident]:
        return [i for i in self.incidents.values() if i.state is IncidentState.OPEN]

    def tick(self, now: datetime) -> list[Incident]:
        """Resolve incidents that have been quiet for ``resolve_after``. Returns them."""
        done = []
        for inc in self.open_incidents:
            if now - inc.last_seen >= self.cfg.resolve_after:
                inc.state = IncidentState.RESOLVED
                inc.resolved_at = inc.last_seen + self.cfg.resolve_after
                done.append(inc)
        return done

    def add(self, alert: Alert) -> Incident | None:
        """Place one alert. Returns its incident, or ``None`` for a duplicate alert."""
        if alert.alert_id in self._seen:
            return None
        self._seen.add(alert.alert_id)
        self.tick(alert.time)

        tokens = self.footprint(alert)
        matches = sorted(
            (
                inc
                for inc in self.open_incidents
                if alert.time - inc.last_seen <= self.cfg.window
                and tokens & self._tokens[inc.incident_id]
            ),
            key=lambda i: (i.first_seen, i.incident_id),
        )
        if not matches:
            inc = Incident(Incident.id_for(alert), alert.time, alert.time)
            self.incidents[inc.incident_id] = inc
            self._tokens[inc.incident_id] = set()
        else:
            inc = matches[0]
            for other in matches[1:]:
                inc.alerts.extend(other.alerts)
                inc.first_seen = min(inc.first_seen, other.first_seen)
                inc.last_seen = max(inc.last_seen, other.last_seen)
                other.alerts = []
                self._tokens[inc.incident_id] |= self._tokens.pop(other.incident_id)
                other.state = IncidentState.MERGED
                other.merged_into = inc.incident_id
        inc.alerts.append(alert)
        self._tokens[inc.incident_id] |= tokens
        inc.last_seen = max(inc.last_seen, alert.time)
        inc.root_device = self.graph.most_central(a.device_id for a in inc.alerts)[0]
        return inc

    def run(self, alerts: Iterable[Alert]) -> list[Incident]:
        """Process alerts in time order; returns every incident that was not merged away."""
        for alert in sorted(alerts, key=lambda a: (a.time, a.alert_id)):
            self.add(alert)
        return [i for i in self.incidents.values() if i.state is not IncidentState.MERGED]


def _link(a: str, b: str) -> tuple[str, ...]:
    return ("link", *sorted((a, b)))
