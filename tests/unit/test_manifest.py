import hashlib
import json
from pathlib import Path

import pytest

from infraguard.datasets.manifest import ChecksumMismatchError, Manifest, fetch, verify

REPO = Path(__file__).parents[2]


def test_committed_manifest_is_well_formed() -> None:
    m = Manifest.load(REPO / "data/manifests/cisco-ie-portflap.json", root=REPO)
    assert m.license == "CDLA-Permissive-1.0"
    assert len(m.source_commit) == 40
    (f,) = m.files
    assert f.url.startswith("https://")
    assert m.source_commit in f.url
    assert len(f.sha256) == 64
    assert "data/raw/" in str(f.local_path)


def test_optical_manifest_pins_files_and_says_there_is_no_license() -> None:
    m = Manifest.load(REPO / "data/manifests/optical-failure.json", root=REPO)
    assert m.license == "none stated"
    assert len(m.files) == 2
    for f in m.files:
        assert m.source_commit in f.url
        assert len(f.sha256) == 64
        assert "data/raw/" in str(f.local_path)


def _manifest(tmp_path: Path, content: bytes, sha: str) -> Manifest:
    (tmp_path / "data").mkdir()
    (tmp_path / "data/file.bin").write_bytes(content)
    spec = {
        "name": "t",
        "license": "x",
        "source_commit": "0" * 40,
        "files": [
            {
                "path": "f",
                "local_path": "data/file.bin",
                "url": "https://example.invalid/f",
                "sha256": sha,
                "bytes": len(content),
            }
        ],
    }
    (tmp_path / "m.json").write_text(json.dumps(spec))
    return Manifest.load(tmp_path / "m.json", root=tmp_path)


def test_existing_file_with_right_checksum_is_used(tmp_path: Path) -> None:
    m = _manifest(tmp_path, b"hello", hashlib.sha256(b"hello").hexdigest())
    assert fetch(m.files[0]) == tmp_path / "data/file.bin"


def test_checksum_mismatch_fails_loudly(tmp_path: Path) -> None:
    m = _manifest(tmp_path, b"tampered", hashlib.sha256(b"hello").hexdigest())
    with pytest.raises(ChecksumMismatchError):
        verify(m.files[0])
