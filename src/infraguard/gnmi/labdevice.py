"""A gNMI server that behaves like a small switch: the collector's test partner.

It serves OpenConfig paths for interface counters and status, CPU, temperature, optics and
boot time, answers ``Get`` for its configuration, and refuses ``Set`` (and counts the
attempts, so tests can prove the collector never tries). Tests and the local lab can make it
misbehave the way real devices do: stall a stream without closing it, drop every stream,
reboot, reject credentials, or have its configuration changed behind our back.

It is not an emulator of any vendor's operating system; the Containerlab lab (``lab/``) runs
real Nokia SR Linux images for that.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import json
import random
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import grpc
from pygnmi.spec.v080 import gnmi_pb2, gnmi_pb2_grpc

from infraguard.gnmi.paths import Elem, Path, from_proto, is_under, parse, to_proto

_LINK_BPS = 10e9


def baseline_config(device_id: str, interfaces: Sequence[str]) -> dict[str, Any]:
    """A reasonably hardened OpenConfig configuration, in JSON_IETF form."""
    return {
        "openconfig-system:system": {
            "config": {"hostname": device_id, "domain-name": "lab.example"},
            "ssh-server": {"config": {"enable": True, "protocol-version": "V2"}},
            "telnet-server": {"config": {"enable": False}},
            "ntp": {
                "config": {"enabled": True},
                "servers": {"server": [{"address": "192.0.2.10", "config": {"port": 123}}]},
            },
            "logging": {
                "remote-servers": {
                    "remote-server": [{"host": "192.0.2.20", "config": {"remote-port": 514}}]
                }
            },
            "aaa": {
                "authentication": {
                    "config": {"authentication-method": ["TACACS_ALL", "LOCAL"]},
                    "users": {
                        "user": [
                            {
                                "username": "admin",
                                "config": {
                                    "role": "SYSTEM_ROLE_ADMIN",
                                    "password-hashed": "$6$lab$9f1c2a",
                                },
                            }
                        ]
                    },
                }
            },
            "grpc-servers": {
                "grpc-server": [
                    {
                        "name": "mgmt",
                        "config": {
                            "enable": True,
                            "port": 57400,
                            "transport-security": True,
                            "certificate-id": "lab-cert",
                        },
                    }
                ]
            },
            "state": {"current-datetime": "volatile, ignored by snapshots"},
        },
        "openconfig-interfaces:interfaces": {
            "interface": [
                {"name": i, "config": {"enabled": True, "description": f"{device_id} {i}"}}
                for i in interfaces
            ]
        },
    }


class LabDevice:
    def __init__(
        self,
        device_id: str,
        interfaces: Sequence[str],
        *,
        username: str = "admin",
        password: str = "admin",  # noqa: S107 - lab device
        seed: int = 0,
        default_interval: float = 10.0,
        clock: Callable[[], float] = time.time,
        root_answers: bool = False,
    ) -> None:
        self.device_id = device_id
        self.interfaces = list(interfaces)
        self.username = username
        self.password = password
        self.default_interval = default_interval
        self.clock = clock
        self.root_answers = root_answers  # answer Get at path "/" with the container inside
        self.rng = random.Random(f"{seed}:{device_id}")  # noqa: S311 - simulation
        self.config = baseline_config(device_id, self.interfaces)
        self.up = dict.fromkeys(self.interfaces, True)
        self.util = {i: self.rng.uniform(0.1, 0.6) for i in self.interfaces}
        self.stalled = False
        self.auth_failures = 0
        self.set_calls = 0
        self.get_calls = 0
        self.subscribe_calls = 0
        self.active_streams = 0
        self._drop_gen = 0
        self.reboot()

    # -- behaviour controls ------------------------------------------------------------

    def reboot(self) -> None:
        self.boot_ns = int(self.clock() * 1e9)
        self._last = self.clock()
        self.counters = {(i, c): 0 for i in self.interfaces for c in ("in", "out", "err")}

    def set_oper(self, interface: str, up: bool) -> None:
        self._advance()
        self.up[interface] = up

    def stall(self, on: bool = True) -> None:
        """Keep streams open but stop sending (a hung telemetry process on the device)."""
        self.stalled = on

    def drop_streams(self) -> None:
        """End every open stream with UNAVAILABLE (a restart of the device's gNMI server)."""
        self._drop_gen += 1

    def set_config(self, path: str, value: Any) -> None:
        """Change configuration out of band, e.g. ``/system/telnet-server/config/enable``."""
        node: Any = self.config
        parts = [p for p in path.split("/") if p]
        for i, part in enumerate(parts):
            key = next((k for k in node if k.split(":", 1)[-1] == part), part)
            if i == len(parts) - 1:
                node[key] = value
            else:
                node = node.setdefault(key, {})

    # -- state model -------------------------------------------------------------------

    def _advance(self) -> None:
        now = self.clock()
        dt_s = max(now - self._last, 0.0)
        self._last = now
        for i in self.interfaces:
            if not self.up[i]:
                continue
            bytes_ = int(self.util[i] * _LINK_BPS / 8 * dt_s)
            self.counters[(i, "in")] += bytes_
            self.counters[(i, "out")] += int(bytes_ * 0.9)
            if self.rng.random() < 0.02:
                self.counters[(i, "err")] += 1

    def state_leaves(self) -> dict[Path, Any]:
        self._advance()
        out: dict[Path, Any] = {
            parse("/system/state/boot-time"): self.boot_ns,
            parse("/components/component[name=CPU0]/cpu/utilization/state/instant"): round(
                self.rng.uniform(15, 35), 1
            ),
            parse("/components/component[name=Chassis]/state/temperature/instant"): round(
                42 + self.rng.gauss(0, 0.5), 1
            ),
        }
        for i in self.interfaces:
            base = (Elem("interfaces"), Elem("interface", (("name", i),)), Elem("state"))
            cnt = (*base, Elem("counters"))
            out[(*base, Elem("oper-status"))] = "UP" if self.up[i] else "DOWN"
            out[(*cnt, Elem("in-octets"))] = self.counters[(i, "in")]
            out[(*cnt, Elem("out-octets"))] = self.counters[(i, "out")]
            out[(*cnt, Elem("in-errors"))] = self.counters[(i, "err")]
            out[(*cnt, Elem("in-fcs-errors"))] = self.counters[(i, "err")]
            out[
                (
                    Elem("components"),
                    Elem("component", (("name", f"xcvr-{i}"),)),
                    Elem("transceiver"),
                    Elem("physical-channels"),
                    Elem("channel", (("index", "0"),)),
                    Elem("state"),
                    Elem("input-power"),
                    Elem("instant"),
                )
            ] = round(-2.5 + self.rng.gauss(0, 0.1), 2) if self.up[i] else -40.0
        return out

    def config_subtree(self, path: Path) -> Any:
        node: Any = self.config
        for e in path:
            if isinstance(node, dict):
                key = next((k for k in node if k.split(":", 1)[-1] == e.name), None)
                if key is None:
                    return None
                node = node[key]
            else:
                return None
        return copy.deepcopy(node)

    def _authorised(self, context: grpc.aio.ServicerContext[Any, Any]) -> bool:
        md = {m.key: m.value for m in (context.invocation_metadata() or ())}
        ok = md.get("username") == self.username and md.get("password") == self.password
        if not ok:
            self.auth_failures += 1
        return ok


def _typed(value: Any, encoding: int) -> gnmi_pb2.TypedValue:
    if encoding == gnmi_pb2.Encoding.PROTO:
        if isinstance(value, bool):
            return gnmi_pb2.TypedValue(bool_val=value)
        if isinstance(value, int):
            return (
                gnmi_pb2.TypedValue(uint_val=value)
                if value >= 0
                else gnmi_pb2.TypedValue(int_val=value)
            )
        if isinstance(value, float):
            return gnmi_pb2.TypedValue(double_val=value)
        return gnmi_pb2.TypedValue(string_val=str(value))
    # JSON_IETF: 64-bit integers are strings, as RFC 7951 requires.
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return gnmi_pb2.TypedValue(json_ietf_val=json.dumps(value).encode())


class _Servicer(gnmi_pb2_grpc.gNMIServicer):  # type: ignore[misc]
    def __init__(self, device: LabDevice) -> None:
        self.d = device

    async def Capabilities(  # noqa: N802 - gRPC method name
        self, request: gnmi_pb2.CapabilityRequest, context: grpc.aio.ServicerContext[Any, Any]
    ) -> gnmi_pb2.CapabilityResponse:
        if not self.d._authorised(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "bad credentials")
        return gnmi_pb2.CapabilityResponse(
            supported_encodings=[gnmi_pb2.Encoding.JSON_IETF, gnmi_pb2.Encoding.PROTO],
            gNMI_version="0.8.0",
        )

    async def Get(  # noqa: N802
        self, request: gnmi_pb2.GetRequest, context: grpc.aio.ServicerContext[Any, Any]
    ) -> gnmi_pb2.GetResponse:
        if not self.d._authorised(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "bad credentials")
        self.d.get_calls += 1
        updates = []
        for p in request.path:
            path = from_proto(request.prefix, p)
            value = self.d.config_subtree(path)
            if value is None:
                await context.abort(grpc.StatusCode.NOT_FOUND, f"no data at {path}")
            if self.d.root_answers:  # as SR Linux does: path "/", container named inside
                key = next(k for k in self.d.config if k.split(":", 1)[-1] == path[0].name)
                p, value = gnmi_pb2.Path(), {key: value}
            updates.append(
                gnmi_pb2.Update(
                    path=p, val=gnmi_pb2.TypedValue(json_ietf_val=json.dumps(value).encode())
                )
            )
        n = gnmi_pb2.Notification(timestamp=time.time_ns(), update=updates)
        return gnmi_pb2.GetResponse(notification=[n])

    async def Set(  # noqa: N802
        self, request: gnmi_pb2.SetRequest, context: grpc.aio.ServicerContext[Any, Any]
    ) -> gnmi_pb2.SetResponse:
        self.d.set_calls += 1
        await context.abort(grpc.StatusCode.PERMISSION_DENIED, "lab device is read-only")
        raise AssertionError  # unreachable: abort raises

    async def Subscribe(  # noqa: N802
        self,
        request_iterator: AsyncIterator[gnmi_pb2.SubscribeRequest],
        context: grpc.aio.ServicerContext[Any, Any],
    ) -> AsyncIterator[gnmi_pb2.SubscribeResponse]:
        d = self.d
        if not d._authorised(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "bad credentials")
        req = None
        async for r in request_iterator:
            req = r
            break
        if req is None or not req.HasField("subscribe"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected a SubscriptionList")
        assert req is not None  # noqa: S101 - for the type checker; abort raised otherwise
        sl = req.subscribe
        if sl.mode != gnmi_pb2.SubscriptionList.Mode.STREAM:
            await context.abort(grpc.StatusCode.UNIMPLEMENTED, "only STREAM subscriptions")
        d.subscribe_calls += 1
        d.active_streams += 1
        try:
            async for resp in self._stream(sl, context):
                yield resp
        finally:
            d.active_streams -= 1

    async def _stream(
        self, sl: gnmi_pb2.SubscriptionList, context: grpc.aio.ServicerContext[Any, Any]
    ) -> AsyncIterator[gnmi_pb2.SubscribeResponse]:
        d = self.d
        on_change = gnmi_pb2.SubscriptionMode.ON_CHANGE
        subs = []
        for s in sl.subscription:
            interval = s.sample_interval / 1e9 if s.sample_interval else d.default_interval
            subs.append((from_proto(sl.prefix, s.path), s.mode == on_change, interval))
        gen = d._drop_gen

        def matching(values: dict[Path, Any], which: Sequence[Any]) -> dict[Path, Any]:
            return {p: v for p, v in values.items() if any(is_under(sp, p) for sp, _, _ in which)}

        def response(values: dict[Path, Any]) -> gnmi_pb2.SubscribeResponse:
            ups = [
                gnmi_pb2.Update(path=to_proto(p), val=_typed(v, sl.encoding))
                for p, v in values.items()
            ]
            n = gnmi_pb2.Notification(timestamp=time.time_ns(), update=ups)
            return gnmi_pb2.SubscribeResponse(update=n)

        while d.stalled:  # a hung device does not answer new subscriptions either
            await asyncio.sleep(0.05)
            if d._drop_gen != gen:
                await context.abort(grpc.StatusCode.UNAVAILABLE, "gNMI server restarting")
        current = d.state_leaves()
        sent = matching(current, subs)
        yield response(sent)
        yield gnmi_pb2.SubscribeResponse(sync_response=True)
        due = {i: time.monotonic() + iv for i, (_, oc, iv) in enumerate(subs) if not oc}
        tick = min([iv for _, oc, iv in subs if not oc] + [1.0]) / 4
        while True:
            await asyncio.sleep(tick)
            if d._drop_gen != gen:
                await context.abort(grpc.StatusCode.UNAVAILABLE, "gNMI server restarting")
            if d.stalled:
                continue
            current = d.state_leaves()
            now = time.monotonic()
            out: dict[Path, Any] = {}
            for i, when in due.items():
                if now >= when:
                    out |= matching(current, [subs[i]])
                    due[i] = now + subs[i][2]
            changed = {
                p: v
                for p, v in matching(current, [s for s in subs if s[1]]).items()
                if sent.get(p) != v
            }
            out |= changed
            sent |= changed
            if out:
                yield response(out)


def self_signed_cert(hostname: str = "localhost") -> tuple[bytes, bytes]:
    """A throwaway key and certificate, like the ones lab devices generate at boot."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return key_pem, cert.public_bytes(serialization.Encoding.PEM)


async def serve(
    device: LabDevice,
    port: int = 0,
    host: str = "127.0.0.1",
    tls: tuple[bytes, bytes] | None = None,
) -> tuple[grpc.aio.Server, int]:
    """Start a gNMI server for ``device``. Returns the server and the port it listens on."""
    server = grpc.aio.server()
    gnmi_pb2_grpc.add_gNMIServicer_to_server(_Servicer(device), server)
    addr = f"{host}:{port}"
    if tls is None:
        bound = server.add_insecure_port(addr)
    else:
        creds = grpc.ssl_server_credentials([tls])
        bound = server.add_secure_port(addr, creds)
    await server.start()
    return server, bound
