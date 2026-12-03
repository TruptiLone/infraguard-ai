"""Measure the gNMI collector (M8) against lab devices or real ones.

    # in-process lab devices, started in a child process:
    uv run python benchmarks/gnmi_collector.py local --devices 20 --interfaces 32 --seconds 60
    # devices from a targets file (the Containerlab SR Linux lab in CI):
    uv run python benchmarks/gnmi_collector.py targets lab/targets.json --seconds 60 \
        --oob-cmd "sudo docker exec clab-infraguard-{device} sr_cli ..." --restart-device leaf-02 \
        --restart-cmd "sudo docker restart clab-infraguard-{device}"

Writes Markdown to stdout. Every number is measured by this script; the machine is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import platform
import resource
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from infraguard.gnmi.client import get_config, wait_ready
from infraguard.gnmi.collector import Session, SessionConfig, TargetState
from infraguard.gnmi.target import Target, load_targets
from infraguard.schemas import TelemetryEvent
from infraguard.security.canonical import canonical, config_hash, dumps
from infraguard.security.diff import diff
from infraguard.security.policy import evaluate

w = sys.stdout.write


def cpu_seconds() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, round(p * (len(s) - 1)))]


class Counting:
    def __init__(self) -> None:
        self.events = 0
        self.metrics: Counter[str] = Counter()

    def __call__(self, events: list[TelemetryEvent]) -> None:
        self.events += len(events)
        self.metrics.update(e.metric_name for e in events)


async def stream(targets: list[Target], cfg: SessionConfig, seconds: float) -> list[Session]:
    sink = Counting()
    sessions = [Session(t, sink, cfg) for t in targets]
    first: dict[str, float] = {}
    t0 = time.monotonic()

    async def watch() -> None:
        while len(first) < len(sessions):
            for s in sessions:
                if s.status.state is TargetState.STREAMING and s.target.device_id not in first:
                    first[s.target.device_id] = time.monotonic() - t0
            await asyncio.sleep(0.01)

    cpu0 = cpu_seconds()
    tasks = [asyncio.create_task(s.run()) for s in sessions]
    watcher = asyncio.create_task(watch())
    await asyncio.sleep(seconds)
    cpu = cpu_seconds() - cpu0
    watcher.cancel()
    for s in sessions:
        s.stop()
    await asyncio.wait(tasks, timeout=10)

    streaming = sum(1 for d in first)
    w(f"**Streaming phase** ({seconds:g} s, sample interval {cfg.sample_interval:g} s)\n\n")
    w("| Measure | Value |\n|---|---:|\n")
    w(f"| Targets streaming | {streaming} of {len(sessions)} |\n")
    if first:
        lat = list(first.values())
        w(
            f"| Connect to first data, median / max | {statistics.median(lat):.2f} s / "
            f"{max(lat):.2f} s |\n"
        )
    w(f"| Events produced | {sink.events:,} ({sink.events / seconds:,.0f}/s) |\n")
    w(f"| Collector CPU | {cpu:.1f} s ({100 * cpu / seconds:.0f}% of one core) |\n")
    if sink.events:
        w(f"| CPU per 1,000 events | {1000 * cpu / sink.events * 1000:.2f} ms |\n")
    unknown: Counter[str] = Counter()
    invalid = 0
    for s in sessions:
        unknown.update(s.mapper.unknown)
        invalid += s.mapper.invalid
    w(f"| Leaves with no mapping rule | {sum(unknown.values()):,} ({len(unknown)} paths) |\n")
    w(f"| Values rejected (unparseable or invalid) | {invalid:,} |\n\n")
    w("Metrics seen: " + ", ".join(f"`{m}` {n:,}" for m, n in sorted(sink.metrics.items())))
    w("\n\n")
    if unknown:
        w(
            "Most frequent unmapped paths: "
            + ", ".join(f"`{p}` ({n})" for p, n in unknown.most_common(8))
            + "\n\n"
        )
    errors = Counter(s.status.last_error for s in sessions if s.status.last_error)
    if errors:
        w("Errors seen: " + "; ".join(f"{e} ({n})" for e, n in errors.most_common(5)) + "\n\n")
    return sessions


async def config_phase(targets: list[Target]) -> None:
    w("**Configuration snapshots** (Get, read twice 2 s apart)\n\n")
    w(
        "| Device | Sections | Hash | Same hash on re-read | Size | "
        "Policy: violation / pass / unknown |\n"
        "|---|---|---|---|---:|---|\n"
    )
    for t in targets:
        paths = list(t.profile.config_paths)
        try:
            a = await get_config(t, paths)
            await asyncio.sleep(2)
            b = await get_config(t, paths)
        except Exception as e:
            w(f"| {t.device_id} | Get failed: {type(e).__name__}: {str(e)[:80]} | | | | |\n")
            continue
        results = evaluate(canonical(a), t.profile.name)
        outcomes = Counter(str(r.outcome) for r in results)
        w(
            f"| {t.device_id} | {', '.join(sorted(a))} | `{config_hash(a)[:12]}` | {config_hash(a) == config_hash(b)} | "
            f"{len(dumps(a)):,} B | {outcomes['violation']} / {outcomes['pass']} / "
            f"{outcomes['unknown']} |\n"
        )
    w("\n")


async def oob_phase(target: Target, cmd: str) -> None:
    paths = list(target.profile.config_paths)
    before = await get_config(target, paths)
    run = cmd.format(device=target.device_id)
    proc = subprocess.run(shlex.split(run), capture_output=True, text=True, timeout=120)  # noqa: S603
    await asyncio.sleep(2)
    after = await get_config(target, paths)
    changes = diff(before, after)
    w(f"**Out-of-band change on {target.device_id}** (`{run}`, exit {proc.returncode})\n\n")
    w(
        f"Hash before `{config_hash(before)[:12]}`, after `{config_hash(after)[:12]}`; "
        f"{len(changes)} change(s): "
        + ", ".join(f"{c.kind} `{c.path}`" for c in changes[:10])
        + "\n\n"
    )
    if proc.returncode:
        w(f"Command output: `{(proc.stderr or proc.stdout).strip()[:300]}`\n\n")


async def restart_phase(target: Target, cmd: str, cfg: SessionConfig, timeout: float) -> None:
    session = Session(target, Counting(), cfg)
    task = asyncio.create_task(session.run())
    t0 = time.monotonic()
    while session.status.state is not TargetState.STREAMING:
        if time.monotonic() - t0 > 60:
            w("Restart phase skipped: the device never streamed.\n\n")
            session.stop()
            return
        await asyncio.sleep(0.05)
    run = cmd.format(device=target.device_id)
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(*shlex.split(run))
    await proc.wait()
    lost = back = None
    while time.monotonic() - start < timeout:
        st = session.status
        if lost is None and st.state is not TargetState.STREAMING:
            lost = time.monotonic() - start
        if lost is not None and st.state is TargetState.STREAMING:
            back = time.monotonic() - start
            break
        await asyncio.sleep(0.05)
    session.stop()
    await asyncio.wait({task}, timeout=10)
    lost_s = "never" if lost is None else f"{lost:.1f} s"
    w(f"**Device restart: {target.device_id}** (`{run}`)\n\n")
    w(
        f"Stream lost after {lost_s}; streaming again after "
        f"{f'not within {timeout:.0f} s' if back is None else f'{back:.1f} s'}; "
        f"{session.status.attempts} connection attempts in total, "
        f"{session.status.stale_count} stale detections. Last error before recovery: "
        f"`{session.status.last_error}`.\n\n"
    )


async def local(args: argparse.Namespace) -> None:
    tmp = Path(tempfile.mkdtemp())
    out = tmp / "targets.json"
    env = {**os.environ, "INFRAGUARD_GNMI_PASSWORD": "admin"}
    cmd = [
        sys.executable,
        "-m",
        "infraguard.gnmi",
        "lab",
        "--count",
        str(args.devices),
        "--interfaces",
        str(args.interfaces),
        "--base-port",
        str(args.base_port),
        "--out",
        str(out),
    ]

    def spawn() -> subprocess.Popen[bytes]:
        return subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603

    child = spawn()
    while not out.exists():
        time.sleep(0.1)
    time.sleep(1)
    targets = load_targets(out, env=env)
    cfg = SessionConfig(sample_interval=args.sample)
    w(
        f"Workload: {args.devices} lab devices x {args.interfaces} interfaces in a separate "
        f"process, OpenConfig paths, JSON_IETF encoding.\n\n"
    )
    await stream(targets, cfg, args.seconds)
    await config_phase(targets[:3])

    # All devices restart at once: how do the sessions come back?
    sessions = [Session(t, Counting(), cfg) for t in targets]
    tasks = [asyncio.create_task(s.run()) for s in sessions]
    while any(s.status.state is not TargetState.STREAMING for s in sessions):
        await asyncio.sleep(0.05)
    child.terminate()
    child.wait()
    await asyncio.sleep(args.outage)
    child = spawn()
    restarted = time.monotonic()
    back: dict[str, float] = {}
    while len(back) < len(sessions) and time.monotonic() - restarted < 180:
        for s in sessions:
            if s.status.state is TargetState.STREAMING and s.target.device_id not in back:
                back[s.target.device_id] = time.monotonic() - restarted
        await asyncio.sleep(0.02)
    attempts = [s.status.attempts for s in sessions]
    for s in sessions:
        s.stop()
    await asyncio.wait(tasks, timeout=10)
    child.terminate()
    child.wait()
    times = list(back.values())
    w(
        f"**All {len(sessions)} devices down for {args.outage:g} s, then back** (backoff 1 s "
        "doubling to 60 s, full jitter)\n\n"
    )
    if times:
        w(
            f"Back to streaming after the devices returned: median {statistics.median(times):.1f} s, "
            f"p95 {pct(times, 0.95):.1f} s, max {max(times):.1f} s; {len(times)} of "
            f"{len(sessions)} recovered within 180 s. Connection attempts per session during the "
            f"outage and recovery: median {statistics.median(attempts):.0f}, max {max(attempts)}.\n\n"
        )
    else:
        w("No session recovered within 180 s.\n\n")


async def external(args: argparse.Namespace) -> None:
    targets = load_targets(Path(args.targets))
    cfg = SessionConfig(sample_interval=args.sample)
    t0 = time.monotonic()
    ready = await wait_ready(targets, args.wait_ready)
    encodings = sorted({e for v in ready.values() for e in v})
    w(
        f"All {len(targets)} devices answered gNMI Capabilities {time.monotonic() - t0:.0f} s "
        f"after the benchmark started; encodings offered: {', '.join(encodings)}.\n\n"
    )
    w(
        f"Workload: {len(targets)} devices from `{args.targets}` "
        f"(profile {targets[0].profile.name}, TLS {targets[0].tls}).\n\n"
    )
    await stream(targets, cfg, args.seconds)
    await config_phase(targets)
    by_name = {t.device_id: t for t in targets}
    if args.oob_cmd:
        await oob_phase(by_name[args.oob_device or targets[0].device_id], args.oob_cmd)
    if args.restart_cmd:
        await restart_phase(
            by_name[args.restart_device or targets[-1].device_id], args.restart_cmd, cfg, 600
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    lo = sub.add_parser("local")
    lo.add_argument("--devices", type=int, default=20)
    lo.add_argument("--interfaces", type=int, default=32)
    lo.add_argument("--base-port", type=int, default=58000)
    lo.add_argument("--outage", type=float, default=10.0)
    ex = sub.add_parser("targets")
    ex.add_argument("targets")
    ex.add_argument("--oob-cmd")
    ex.add_argument("--oob-device")
    ex.add_argument("--restart-cmd")
    ex.add_argument("--restart-device")
    ex.add_argument("--wait-ready", type=float, default=300.0, help="seconds to wait for boot")
    for p in (lo, ex):
        p.add_argument("--seconds", type=float, default=60.0)
        p.add_argument("--sample", type=float, default=1.0)
    args = ap.parse_args()
    w(
        f"Produced by `benchmarks/gnmi_collector.py {args.mode}` on "
        f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC. Machine: {platform.machine()}, "
        f"{os.cpu_count()} vCPUs, Python {platform.python_version()}.\n\n"
    )
    asyncio.run(local(args) if args.mode == "local" else external(args))


if __name__ == "__main__":
    main()
