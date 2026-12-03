"""Devices to collect from, how to reach them, and how long to wait between attempts.

Targets come from a JSON file (``lab/targets.json`` for the Containerlab lab):

    {"defaults": {"username": "admin", "password_env": "INFRAGUARD_GNMI_PASSWORD",
                  "profile": "srl-native", "tls": "skip-verify", "site_id": "lab"},
     "targets": [{"device_id": "leaf-01", "address": "clab-infraguard-leaf-01:57400"}]}

Passwords are never stored in the file: ``password_env`` names an environment variable.
"""

from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import SecretStr

from infraguard.gnmi.mapping import PROFILES, Profile

TlsMode = Literal["insecure", "tls", "skip-verify"]


@dataclass(frozen=True)
class Target:
    device_id: str
    address: str  # host:port
    site_id: str = "lab"
    username: str = "admin"
    password: SecretStr = field(default_factory=lambda: SecretStr(""))
    profile: Profile = PROFILES["openconfig"]
    tls: TlsMode = "insecure"  # "skip-verify" trusts whatever certificate the device shows
    ca_file: str | None = None

    @property
    def host_port(self) -> tuple[str, int]:
        host, _, port = self.address.rpartition(":")
        return host, int(port)


def load_targets(path: Path, env: dict[str, str] | None = None) -> list[Target]:
    env = dict(os.environ) if env is None else env
    data = json.loads(path.read_text())
    defaults: dict[str, Any] = data.get("defaults", {})
    out = []
    for raw in data["targets"]:
        t = {**defaults, **raw}
        password_env = t.pop("password_env", None)
        if "password" in t:
            raise ValueError("put passwords in an environment variable (password_env)")
        profile = t.pop("profile", "openconfig")
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile!r}; known: {sorted(PROFILES)}")
        if t.get("tls", "insecure") not in ("insecure", "tls", "skip-verify"):
            raise ValueError(f"unknown tls mode {t['tls']!r}")
        out.append(
            Target(
                **t,
                profile=PROFILES[profile],
                password=SecretStr(env.get(password_env, "") if password_env else ""),
            )
        )
    names = [t.device_id for t in out]
    if len(set(names)) != len(names):
        raise ValueError("duplicate device_id in targets file")
    return out


class Backoff:
    """Exponential backoff with *full jitter*: wait a random time in [0, min(cap, base*2^n)].

    Jitter matters when many collectors (or many sessions in one) lose a device at the same
    moment: without it they all retry in lockstep and hit it together again.
    """

    def __init__(
        self, base: float = 1.0, cap: float = 60.0, rng: random.Random | None = None
    ) -> None:
        if base <= 0 or cap < base:
            raise ValueError("need 0 < base <= cap")
        self.base = base
        self.cap = cap
        self.rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self.attempt = 0

    def ceiling(self) -> float:
        return float(min(self.cap, self.base * 2.0 ** max(self.attempt - 1, 0)))

    def next(self) -> float:
        self.attempt += 1
        return self.rng.uniform(0, self.ceiling())

    def reset(self) -> None:
        self.attempt = 0
