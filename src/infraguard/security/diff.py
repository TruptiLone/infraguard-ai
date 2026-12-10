"""Structural differences between two configurations, with secrets redacted.

A diff names *where* something changed (``/system/telnet-server/config/enable``) and how.
Values of keys that look secret (passwords, keys, communities) are never shown, only that
they changed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from infraguard.security.canonical import canonical, identity

SECRET = re.compile(r"password|secret|private|key-|-key$|^key$|community|token|hash", re.I)
REDACTED = "<redacted>"


@dataclass(frozen=True, slots=True)
class Change:
    path: str
    kind: Literal["added", "removed", "changed"]
    old: Any = None
    new: Any = None


def redact(value: Any) -> Any:
    """Replace the values of secret-looking keys anywhere inside ``value``."""
    if isinstance(value, dict):
        return {k: REDACTED if SECRET.search(k) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def _show(path: str, value: Any) -> Any:
    leaf = path.rsplit("/", 1)[-1].split("[", 1)[0]
    if value is not None and SECRET.search(leaf):
        return REDACTED
    return redact(value)


def _walk(old: Any, new: Any, path: str, out: list[Change]) -> None:
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(old.keys() | new.keys()):
            p = f"{path}/{k}" if not k.startswith("/") else k
            if k not in new:
                out.append(Change(p, "removed", old=_show(p, old[k])))
            elif k not in old:
                out.append(Change(p, "added", new=_show(p, new[k])))
            else:
                _walk(old[k], new[k], p, out)
        return
    if (
        isinstance(old, list)
        and isinstance(new, list)
        and all(isinstance(i, dict) and identity(i) for i in old + new)
    ):

        def keyed(items: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
            return {identity(i): i for i in items}  # type: ignore[misc]

        a, b = keyed(old), keyed(new)
        for ident in sorted(a.keys() | b.keys()):
            p = f"{path}[{ident[0]}={ident[1]}]"
            if ident not in b:
                out.append(Change(p, "removed", old=_show(p, a[ident])))
            elif ident not in a:
                out.append(Change(p, "added", new=_show(p, b[ident])))
            else:
                _walk(a[ident], b[ident], p, out)
        return
    if old != new:
        out.append(Change(path or "/", "changed", _show(path, old), _show(path, new)))


def diff(old: Any, new: Any) -> list[Change]:
    out: list[Change] = []
    _walk(canonical(old), canonical(new), "", out)
    return out
