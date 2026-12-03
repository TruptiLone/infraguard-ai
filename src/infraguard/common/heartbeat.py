"""Liveness for worker loops (Kubernetes exec probe).

A worker's metrics HTTP server runs in its own thread, so it keeps answering while the main
loop is stuck. Instead each loop iteration touches a file, and the probe
``python -m infraguard.common.heartbeat --max-age 120`` fails when the file is too old.
A loop that is running but failing (database down) still beats: restarting the pod would
not bring the database back, so liveness only catches a hung process.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

ENV = "INFRAGUARD_HEARTBEAT_FILE"


def beat(path: str | None = None) -> None:
    """Touch the heartbeat file; a no-op when none is configured (tests, compose)."""
    target = path or os.environ.get(ENV)
    if not target:
        return
    p = Path(target)
    p.touch()
    os.utime(p)


def age(path: str, now: float | None = None) -> float | None:
    """Seconds since the last beat, or None if the worker never beat."""
    try:
        mtime = Path(path).stat().st_mtime
    except FileNotFoundError:
        return None
    return (time.time() if now is None else now) - mtime


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m infraguard.common.heartbeat")
    ap.add_argument("--file", default=os.environ.get(ENV, "/tmp/heartbeat"))  # noqa: S108
    ap.add_argument("--max-age", type=float, required=True, help="seconds")
    args = ap.parse_args(argv)
    seconds = age(args.file)
    if seconds is None or seconds > args.max_age:
        print(f"no heartbeat in {args.max_age:.0f} s ({args.file})")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
