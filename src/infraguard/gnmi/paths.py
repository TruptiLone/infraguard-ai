"""gNMI paths as text and as protobuf messages.

A gNMI path is a list of elements, each with a name and optional keys:
``/interfaces/interface[name=Ethernet1]/state/counters/in-octets``. Key values may contain
``/`` (``ethernet-1/1``), so the text form is parsed character by character, not split.

Inside InfraGuard a path is a tuple of ``Elem(name, keys)``, which is hashable and easy to
match against a pattern whose key values may be ``*``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from pygnmi.spec.v080 import gnmi_pb2


@dataclass(frozen=True, slots=True)
class Elem:
    name: str
    keys: tuple[tuple[str, str], ...] = ()  # sorted (key, value) pairs

    @property
    def key_map(self) -> dict[str, str]:
        return dict(self.keys)

    def __str__(self) -> str:
        return self.name + "".join(f"[{k}={v}]" for k, v in self.keys)


Path = tuple[Elem, ...]


def strip_module(name: str) -> str:
    """``openconfig-interfaces:interfaces`` -> ``interfaces`` (JSON_IETF module prefixes)."""
    return name.split(":", 1)[1] if ":" in name else name


def parse(text: str) -> Path:
    """Parse ``/a/b[k=v][k2=v2]/c`` into elements. Raises ``ValueError`` on bad syntax."""
    elems: list[Elem] = []
    name: list[str] = []
    keys: dict[str, str] = {}
    i, n = 0, len(text)

    def flush() -> None:
        if name:
            elems.append(Elem(strip_module("".join(name)), tuple(sorted(keys.items()))))
        elif keys:
            raise ValueError(f"key without an element name in {text!r}")
        name.clear()
        keys.clear()

    while i < n:
        c = text[i]
        if c == "/":
            flush()
            i += 1
        elif c == "[":
            end = text.find("]", i)
            if end < 0:
                raise ValueError(f"unclosed '[' in {text!r}")
            k, sep, v = text[i + 1 : end].partition("=")
            if not sep or not k:
                raise ValueError(f"bad key {text[i : end + 1]!r} in {text!r}")
            keys[k] = v
            i = end + 1
        else:
            name.append(c)
            i += 1
    flush()
    return tuple(elems)


def to_text(path: Sequence[Elem]) -> str:
    return "/" + "/".join(str(e) for e in path)


def to_proto(path: Sequence[Elem], origin: str = "") -> gnmi_pb2.Path:
    return gnmi_pb2.Path(
        origin=origin,
        elem=[gnmi_pb2.PathElem(name=e.name, key=dict(e.keys)) for e in path],
    )


def from_proto(*parts: gnmi_pb2.Path | None) -> Path:
    """Join a notification's prefix and an update's path into one path."""
    out: list[Elem] = []
    for p in parts:
        if p is None:
            continue
        if p.elem:
            out.extend(Elem(strip_module(e.name), tuple(sorted(e.key.items()))) for e in p.elem)
        elif p.element:  # deprecated string form, still sent by some old devices
            out.extend(parse("/" + "/".join(p.element)))
    return tuple(out)


def match(pattern: Sequence[Elem], path: Sequence[Elem]) -> dict[str, str] | None:
    """Match ``path`` exactly against ``pattern``. Key value ``*`` matches anything.

    Returns the values captured by ``*`` keys (by key name), or ``None`` if no match.
    """
    if len(pattern) != len(path):
        return None
    return _match_elems(pattern, path)


def is_under(prefix: Sequence[Elem], path: Sequence[Elem]) -> bool:
    """True if ``path`` is ``prefix`` or inside it (a subscription to a container)."""
    return len(prefix) <= len(path) and _match_elems(prefix, path[: len(prefix)]) is not None


def _match_elems(pattern: Iterable[Elem], path: Iterable[Elem]) -> dict[str, str] | None:
    captured: dict[str, str] = {}
    for pe, e in zip(pattern, path, strict=True):
        if pe.name != e.name and pe.name != "*":
            return None
        have = e.key_map
        for k, v in pe.keys:
            if k not in have:
                return None
            if v == "*":
                captured[k] = have[k]
            elif have[k] != v:
                return None
    return captured
