"""Measure a correlation run against the scripted ground truth (ADR-014).

* **Alert reduction**: alerts / incidents. Higher means fewer things for a person to look at.
  Noise alerts *should* stay one-alert incidents, so the reduction on real faults (their
  alerts / incidents they lead) is reported too.
* **Missed faults**: real faults that do not lead any incident (their alerts were absorbed
  into another fault's incident). An operator would not see them as separate problems.
* **Split faults**: real faults whose alerts ended up in more than one incident.
* **Mixed incidents**: incidents holding alerts from more than one real fault.
* **Root cause correct**: incidents led by a real fault whose guessed root device is the failed
  device (device faults) or either end of the failed link (link faults).
* **Noise kept apart**: noise alerts that ended up in an incident of their own.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from infraguard.correlation.model import Incident
from infraguard.correlation.scenarios import Scenario


@dataclass(frozen=True, slots=True)
class CorrelationReport:
    alerts: int
    incidents: int
    real_faults: int
    missed_faults: int
    split_faults: int
    mixed_incidents: int
    led_incidents: int  # incidents whose dominant cause is a real fault
    root_correct: int
    noise_alerts: int
    noise_alone: int

    @property
    def reduction(self) -> float:
        return self.alerts / self.incidents if self.incidents else 0.0

    @property
    def real_reduction(self) -> float:
        real_alerts = self.alerts - self.noise_alerts
        return real_alerts / self.led_incidents if self.led_incidents else 0.0


def evaluate(scenario: Scenario, incidents: list[Incident]) -> CorrelationReport:
    faults = {f.fault_id: f for f in scenario.faults}
    real = {fid for fid, f in faults.items() if not f.is_noise}
    leaders: set[str] = set()
    where: dict[str, set[str]] = {}
    mixed = led = root_ok = noise_alone = 0
    for inc in incidents:
        causes = Counter(scenario.cause[a.alert_id] for a in inc.alerts)
        for fid in causes:
            where.setdefault(fid, set()).add(inc.incident_id)
        real_causes = [fid for fid in causes if fid in real]
        if len(real_causes) > 1:
            mixed += 1
        if real_causes:
            top = max(real_causes, key=lambda fid: (causes[fid], fid))
            leaders.add(top)
            led += 1
            f = faults[top]
            if inc.root_device in {f.device_id, f.peer_id}:
                root_ok += 1
        elif len(causes) == 1:
            noise_alone += 1

    noise_alerts = sum(1 for a in scenario.alerts if faults[scenario.cause[a.alert_id]].is_noise)
    return CorrelationReport(
        alerts=len(scenario.alerts),
        incidents=len(incidents),
        real_faults=len(real),
        missed_faults=len(real - leaders),
        split_faults=sum(1 for fid in real if len(where.get(fid, ())) > 1),
        mixed_incidents=mixed,
        led_incidents=led,
        root_correct=root_ok,
        noise_alerts=noise_alerts,
        noise_alone=noise_alone,
    )
