"""Security service: snapshot every device's configuration and turn evidence into findings.

One cycle (every ``interval``, 5 minutes by default):

1. For each target, ``Get`` its configuration (read-only), canonicalise and hash it, and
   store a snapshot if the hash changed since the last one.
2. Compare with the approved baseline: none yet -> ``no_baseline`` (info); different ->
   ``unapproved_change`` (high), with a redacted diff against the baseline.
3. Run the policy rules; every violation is a finding.
4. Read the collector's status: stale telemetry and rejected credentials become findings,
   and rejections on several devices within a few minutes become one fleet-level finding.
5. Open what was found; resolve what was checked and is gone. A device whose configuration
   could not be read keeps its configuration findings and gets ``config_unreachable``.
6. (M11) Hand each *newly opened* high-severity change, policy or credential finding to
   ``on_new_finding``, which starts an agent investigation (self-defending config, ADR-023).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from prometheus_client import Gauge, Histogram

from infraguard.common.heartbeat import beat
from infraguard.gnmi.client import get_config
from infraguard.gnmi.paths import Path
from infraguard.gnmi.target import Target
from infraguard.security import findings as F  # noqa: N812
from infraguard.security import repository as repo
from infraguard.security.canonical import canonical, config_hash
from infraguard.security.defense import triggers_defense
from infraguard.security.diff import diff
from infraguard.security.policy import Outcome, evaluate

log = logging.getLogger(__name__)

OPEN_FINDINGS = Gauge("infraguard_security_findings_open", "Open findings", ["severity"])
CYCLE_SECONDS = Histogram(
    "infraguard_security_cycle_seconds",
    "Time for one snapshot-and-evaluate cycle",
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)

Fetch = Callable[[Target, list[Path]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class CycleResult:
    snapshots_taken: int
    unreachable: list[str]
    findings: list[F.Finding]
    resolved: int
    unknown_rules: int
    newly_opened: list[str] = field(default_factory=list)


class SecurityService:
    def __init__(
        self,
        conn: psycopg.Connection[Any],
        targets: list[Target],
        *,
        fetch: Fetch = get_config,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        stale_after: timedelta = timedelta(seconds=90),
        fleet_auth_threshold: int = 3,
        fleet_auth_window: timedelta = timedelta(minutes=5),
        concurrency: int = 16,
        on_new_finding: Callable[[str], None] | None = None,
    ) -> None:
        self.conn = conn
        self.targets = targets
        self.fetch = fetch
        self.clock = clock
        self.stale_after = stale_after
        self.fleet_auth_threshold = fleet_auth_threshold
        self.fleet_auth_window = fleet_auth_window
        self.concurrency = concurrency
        self.on_new_finding = on_new_finding

    async def _snapshots(self) -> dict[str, dict[str, Any] | Exception]:
        sem = asyncio.Semaphore(self.concurrency)

        async def one(t: Target) -> tuple[str, dict[str, Any] | Exception]:
            async with sem:
                try:
                    return t.device_id, await self.fetch(t, list(t.profile.config_paths))
                except Exception as e:
                    return t.device_id, e

        return dict(await asyncio.gather(*(one(t) for t in self.targets)))

    def run_once(self) -> CycleResult:
        started = datetime.now(UTC)
        now = self.clock()
        fetched = asyncio.run(self._snapshots())
        by_id = {t.device_id: t for t in self.targets}
        baselines = repo.baselines(self.conn)
        found: list[F.Finding] = []
        evaluated: dict[str, set[str]] = {}
        taken = unknown = 0
        unreachable = []

        for device_id, cfg in sorted(fetched.items()):
            if isinstance(cfg, Exception):
                unreachable.append(device_id)
                found.append(
                    F.Finding(
                        device_id,
                        F.UNREACHABLE,
                        "get_config",
                        "low",
                        "configuration could not be read; changes cannot be checked",
                        {"error": f"{type(cfg).__name__}: {cfg}"[:500]},
                    )
                )
                evaluated[device_id] = {F.UNREACHABLE}
                continue
            evaluated[device_id] = set(F.CONFIG_KINDS)
            config = canonical(cfg)
            h = config_hash(config)
            taken += repo.save_snapshot(self.conn, device_id, now, h, config)
            approved = baselines.get(device_id)
            if approved is None:
                found.append(
                    F.Finding(
                        device_id,
                        F.NO_BASELINE,
                        "baseline",
                        "info",
                        "no approved configuration yet: approve one to detect changes",
                        {"current_hash": h},
                    )
                )
            elif approved != h:
                base = repo.snapshot_by_hash(self.conn, device_id, approved) or {}
                changes = diff(base, config)
                found.append(
                    F.Finding(
                        device_id,
                        F.UNAPPROVED,
                        "baseline",
                        "high",
                        f"configuration differs from the approved baseline ({len(changes)} "
                        "change(s))",
                        {
                            "baseline_hash": approved,
                            "current_hash": h,
                            "changes": [asdict(c) for c in changes[:50]],
                        },
                    )
                )
            for r in evaluate(config, by_id[device_id].profile.name):
                if r.outcome is Outcome.VIOLATION:
                    found.append(
                        F.Finding(device_id, F.POLICY, r.rule, r.severity, r.summary, {"hash": h})
                    )
                elif r.outcome is Outcome.UNKNOWN:
                    unknown += 1

        found.extend(self._collector_findings(now, evaluated))
        was_open = {
            r[0]
            for r in self.conn.execute(
                "SELECT finding_id FROM security_findings WHERE state = 'open'"
            ).fetchall()
        }
        _, resolved = repo.sync_findings(self.conn, now, evaluated, found)
        new = sorted(
            {
                f.finding_id
                for f in found
                if f.finding_id not in was_open and triggers_defense(f.kind, f.severity)
            }
        )
        if self.on_new_finding is not None:
            for finding_id in new:
                try:
                    self.on_new_finding(finding_id)
                except Exception:  # a workflow engine outage must not stop the security cycle
                    log.exception("could not start an investigation for %s", finding_id)
        counts = dict(
            self.conn.execute(
                "SELECT severity, count(*) FROM security_findings WHERE state = 'open' "
                "GROUP BY severity"
            ).fetchall()
        )
        for sev in ("info", "low", "medium", "high"):
            OPEN_FINDINGS.labels(sev).set(counts.get(sev, 0))
        CYCLE_SECONDS.observe((datetime.now(UTC) - started).total_seconds())
        return CycleResult(taken, unreachable, found, resolved, unknown, new)

    def _collector_findings(self, now: datetime, evaluated: dict[str, set[str]]) -> list[F.Finding]:
        out: list[F.Finding] = []
        rejected_at: list[datetime] = []
        rejected_devices: list[str] = []
        for row in repo.collector_status(self.conn):
            d = row["device_id"]
            evaluated.setdefault(d, set()).update(F.COLLECTOR_KINDS)
            if row["last_auth_failure"] is not None and row["auth_failures"] > 0:
                rejected_at.append(row["last_auth_failure"])
                rejected_devices.append(d)
            if row["state"] == "auth_failed":
                out.append(
                    F.Finding(
                        d,
                        F.AUTH,
                        "credentials",
                        "high",
                        "device rejects the collector's credentials; collection stopped to "
                        "avoid locking the account",
                        {"auth_failures": row["auth_failures"], "error": row["last_error"]},
                    )
                )
            last = row["last_update"]
            if last is None or now - last > self.stale_after:
                age = "never" if last is None else f"{(now - last).total_seconds():.0f} s ago"
                out.append(
                    F.Finding(
                        d,
                        F.STALE,
                        "telemetry",
                        "medium",
                        f"no telemetry from the device (last update {age})",
                        {"state": row["state"], "error": row["last_error"]},
                    )
                )
        evaluated.setdefault("fleet", set()).add(F.FLEET_AUTH)
        if F.burst(rejected_at, self.fleet_auth_threshold, self.fleet_auth_window):
            out.append(
                F.Finding(
                    "fleet",
                    F.FLEET_AUTH,
                    "credentials",
                    "high",
                    f"{len(rejected_devices)} devices rejected the collector's credentials "
                    "within minutes: rotated secret or account lockout?",
                    {"devices": sorted(rejected_devices)},
                )
            )
        return out

    def run(self, interval_s: float, stop: Callable[[], bool] = lambda: False) -> None:
        import time

        while not stop():
            try:
                r = self.run_once()
                log.info(
                    "security cycle: %d snapshots, %d findings, %d resolved, %d unreachable",
                    r.snapshots_taken,
                    len(r.findings),
                    r.resolved,
                    len(r.unreachable),
                )
            except psycopg.Error:
                log.exception("security cycle failed; retrying next interval")
            beat()
            time.sleep(interval_s)
