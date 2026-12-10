"""Security command line.

python -m infraguard.security run                     # snapshot + evaluate every 5 min
python -m infraguard.security once                    # one cycle, print a summary
python -m infraguard.security approve leaf-01 --by trupti [--note "..."]
python -m infraguard.security approve --all --by trupti   # first onboarding only
python -m infraguard.security diff leaf-01            # latest snapshot vs baseline
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
from collections.abc import Callable
from pathlib import Path

from infraguard.common.db import connect
from infraguard.common.logging import configure_logging
from infraguard.common.settings import Settings, get_settings
from infraguard.gnmi.target import load_targets
from infraguard.security import repository as repo
from infraguard.security.diff import diff


def _defense_starter(settings: Settings) -> Callable[[str], None] | None:
    """Self-defending config (ADR-023): new high findings start an agent investigation."""
    if not settings.temporal_address:
        return None
    from infraguard.workflows.client import AgentWorkflowStarter

    return AgentWorkflowStarter(
        settings.temporal_address,
        settings.temporal_namespace,
        settings.temporal_task_queue,
        "finding",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.security")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="run the security service")
    sub.add_parser("once", help="run one cycle and print what was found")
    a = sub.add_parser("approve", help="approve a device's latest configuration as baseline")
    a.add_argument("device_id", nargs="?")
    a.add_argument("--all", action="store_true", help="every device without a baseline")
    a.add_argument("--by", required=True, help="who approves (recorded)")
    a.add_argument("--note", default="")
    d = sub.add_parser("diff", help="show a device's changes since its baseline")
    d.add_argument("device_id")
    args = ap.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)

    with connect(settings) as conn:
        if args.cmd in ("run", "once"):
            from datetime import timedelta

            from prometheus_client import start_http_server

            from infraguard.security.service import SecurityService

            svc = SecurityService(
                conn,
                load_targets(Path(settings.gnmi_targets_path)),
                stale_after=timedelta(seconds=settings.security_stale_after_s),
                on_new_finding=_defense_starter(settings),
            )
            if args.cmd == "once":
                r = svc.run_once()
                for f in r.findings:
                    print(f"{f.severity:6} {f.device_id:10} {f.kind:28} {f.summary}")
                print(
                    f"{r.snapshots_taken} snapshots stored, {r.resolved} findings resolved, "
                    f"{len(r.unreachable)} unreachable, {r.unknown_rules} rule checks unknown"
                )
                return 0
            start_http_server(settings.metrics_port)
            stopped = False

            def stop(*_: object) -> None:
                nonlocal stopped
                stopped = True

            signal.signal(signal.SIGTERM, stop)
            svc.run(settings.security_interval_s, lambda: stopped)
            return 0

        if args.cmd == "approve":
            if bool(args.device_id) == args.all:
                ap.error("give a device_id or --all")
            have = repo.baselines(conn)
            devices: list[str] = (
                [args.device_id]
                if args.device_id
                else [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT DISTINCT device_id FROM config_snapshots ORDER BY 1"
                    ).fetchall()
                    if r[0] not in have
                ]
            )
            for dev in devices:
                latest = repo.latest_snapshot(conn, dev)
                if latest is None:
                    print(
                        f"{dev}: no snapshot yet; run the security service first", file=sys.stderr
                    )
                    return 1
                repo.approve(conn, dev, latest[1], args.by, args.note)
                print(f"{dev}: approved {latest[1][:12]} as baseline (by {args.by})")
            return 0

        latest = repo.latest_snapshot(conn, args.device_id)
        base_hash = repo.baselines(conn).get(args.device_id)
        if latest is None or base_hash is None:
            print("need both a snapshot and a baseline", file=sys.stderr)
            return 1
        base = repo.snapshot_by_hash(conn, args.device_id, base_hash) or {}
        for c in diff(base, latest[2]):
            print(f"{c.kind:8} {c.path}  {json.dumps(c.old)} -> {json.dumps(c.new)}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
