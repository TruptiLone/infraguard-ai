"""Load dataset manifests, download files and verify SHA-256 checksums.

Raw data never goes into git. The manifest pins the exact upstream commit, URL, size and
checksum so anyone can reproduce the same bytes, and a mismatch fails loudly.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import urllib.request
from dataclasses import dataclass
from pathlib import Path


class ChecksumMismatchError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ManifestFile:
    path: str
    local_path: Path
    url: str
    sha256: str
    bytes: int


@dataclass(frozen=True, slots=True)
class Manifest:
    name: str
    license: str
    source_commit: str
    files: tuple[ManifestFile, ...]

    @classmethod
    def load(cls, path: Path, *, root: Path | None = None) -> Manifest:
        data = json.loads(path.read_text())
        base = root or Path.cwd()
        files = tuple(
            ManifestFile(
                path=f["path"],
                local_path=base / f["local_path"],
                url=f["url"],
                sha256=f["sha256"],
                bytes=int(f["bytes"]),
            )
            for f in data["files"]
        )
        return cls(data["name"], data["license"], data["source_commit"], files)


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def verify(file: ManifestFile) -> None:
    actual = sha256_of(file.local_path)
    if actual != file.sha256:
        raise ChecksumMismatchError(f"{file.local_path}: expected {file.sha256}, got {actual}")


def fetch(file: ManifestFile, *, timeout: float = 120.0) -> Path:
    """Download if missing, then verify. A partial or corrupt download is never kept."""
    if file.local_path.exists():
        verify(file)
        return file.local_path
    if not file.url.startswith("https://"):
        raise ValueError("only https URLs are allowed")
    file.local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.local_path.with_suffix(file.local_path.suffix + ".part")
    with urllib.request.urlopen(file.url, timeout=timeout) as resp, tmp.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(resp, out)
    try:
        if sha256_of(tmp) != file.sha256:
            raise ChecksumMismatchError(f"downloaded {file.url} does not match the manifest")
    except ChecksumMismatchError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(file.local_path)
    return file.local_path


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Fetch and verify the files of a dataset manifest")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    manifest = Manifest.load(args.manifest)
    print(f"{manifest.name} ({manifest.license}, upstream {manifest.source_commit[:12]})")
    for f in manifest.files:
        fetch(f)
        print(f"  ok  {f.local_path}  sha256={f.sha256[:12]}…  {f.bytes:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
