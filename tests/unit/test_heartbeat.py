"""Worker liveness file (k8s exec probe)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from infraguard.common.heartbeat import age, beat, main


def test_probe_fails_before_the_first_beat_and_when_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "hb"
    assert main(["--file", str(f), "--max-age", "60"]) == 1
    beat()  # no file configured: nothing happens
    assert not f.exists()
    monkeypatch.setenv("INFRAGUARD_HEARTBEAT_FILE", str(f))
    beat()
    assert main(["--file", str(f), "--max-age", "60"]) == 0
    os.utime(f, (f.stat().st_atime, f.stat().st_mtime - 120))
    assert main(["--file", str(f), "--max-age", "60"]) == 1
    assert 119 < (age(str(f)) or 0) < 130
