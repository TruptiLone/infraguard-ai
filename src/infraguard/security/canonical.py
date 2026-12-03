"""Canonical configuration: the same configuration always gives the same bytes and hash.

Devices return configuration with module prefixes (``openconfig-system:system``), lists in
whatever order they keep them, and sometimes operational ``state`` mixed in. None of that is
a change anyone made, so it must not change the hash:

* module prefixes are stripped from keys;
* ``state``, ``counters`` and ``statistics`` subtrees are dropped (they move by themselves);
* lists of objects are sorted by their identity (``name``, ``address``, ...), because YANG
  lists are keyed, not ordered. Lists of plain values keep their order: in
  ``authentication-method: [TACACS, LOCAL]`` the order is the meaning.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

VOLATILE = frozenset({"state", "counters", "statistics"})
IDENTITY_KEYS = ("name", "address", "host", "username", "index", "id", "sequence-id")


def _key(k: str) -> str:
    return k.split(":", 1)[1] if ":" in k and not k.startswith("/") else k


def identity(item: dict[str, Any]) -> tuple[str, str] | None:
    for k in IDENTITY_KEYS:
        if k in item and not isinstance(item[k], dict | list):
            return k, str(item[k])
    return None


def canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {_key(k): canonical(v) for k, v in sorted(value.items()) if _key(k) not in VOLATILE}
    if isinstance(value, list):
        items = [canonical(v) for v in value]
        if items and all(isinstance(i, dict) for i in items):
            return sorted(items, key=lambda i: json.dumps(identity(i) or i, sort_keys=True))
        return items
    return value


def dumps(value: Any) -> bytes:
    return json.dumps(canonical(value), sort_keys=True, separators=(",", ":")).encode()


def config_hash(value: Any) -> str:
    return hashlib.sha256(dumps(value)).hexdigest()
