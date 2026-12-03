"""Opening gNMI channels and the read-only calls InfraGuard makes (Capabilities, Get).

There is deliberately no wrapper for ``Set``: nothing in InfraGuard writes to a device until
a human-approved change path exists (ADR-016).
"""

from __future__ import annotations

import asyncio
import ssl
from typing import Any

import grpc
from pygnmi.spec.v080 import gnmi_pb2, gnmi_pb2_grpc

from infraguard.gnmi.mapping import decode
from infraguard.gnmi.paths import Path, from_proto, strip_module, to_proto, to_text
from infraguard.gnmi.target import Target

AUTH_CODES = frozenset({grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED})


def metadata(target: Target) -> tuple[tuple[str, str], ...]:
    return (("username", target.username), ("password", target.password.get_secret_value()))


def _server_name(cert_pem: str) -> str | None:
    from cryptography import x509
    from cryptography.x509.oid import NameOID

    cert = x509.load_pem_x509_certificate(cert_pem.encode())
    try:
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = sans.get_values_for_type(x509.DNSName)
        if names:
            return str(names[0])
    except x509.ExtensionNotFound:
        pass
    cns = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(cns[0].value) if cns else None


async def make_channel(target: Target) -> grpc.aio.Channel:
    options: list[tuple[str, Any]] = [
        ("grpc.max_receive_message_length", 64 * 1024 * 1024),
        ("grpc.keepalive_time_ms", 30_000),
        # Each channel gets its own connection state. Otherwise gRPC shares one per address
        # across channels, and a new channel to a device that just came back inherits the
        # old connection's retry backoff and fails at once with "connection refused".
        ("grpc.use_local_subchannel_pool", 1),
    ]
    if target.tls == "insecure":
        return grpc.aio.insecure_channel(target.address, options=options)
    if target.tls == "tls":
        root = open(target.ca_file, "rb").read() if target.ca_file else None  # noqa: SIM115
        return grpc.aio.secure_channel(
            target.address, grpc.ssl_channel_credentials(root), options=options
        )
    # skip-verify: Python gRPC cannot turn verification off, so trust the certificate the
    # device presents right now (as pygnmi does). Lab use only: it does not stop an attacker
    # who is already in the path when we connect.
    pem = await asyncio.to_thread(ssl.get_server_certificate, target.host_port, timeout=10)
    name = _server_name(pem)
    if name:
        options.append(("grpc.ssl_target_name_override", name))
    creds = grpc.ssl_channel_credentials(pem.encode())
    return grpc.aio.secure_channel(target.address, creds, options=options)


async def get_config(target: Target, paths: list[Path], timeout: float = 30) -> dict[str, Any]:
    """Read configuration (``GetRequest.type = CONFIG``) as ``{path text: JSON value}``."""
    async with await make_channel(target) as channel:
        stub = gnmi_pb2_grpc.gNMIStub(channel)
        req = gnmi_pb2.GetRequest(
            path=[to_proto(p) for p in paths],
            type=gnmi_pb2.GetRequest.DataType.CONFIG,
            encoding=gnmi_pb2.Encoding.JSON_IETF,
        )
        resp = await stub.Get(req, metadata=metadata(target), timeout=timeout)
    out: dict[str, Any] = {}
    for n in resp.notification:
        for u in n.update:
            path, value = from_proto(n.prefix, u.path), decode(u.val)
            if not path and isinstance(value, dict):
                # Some devices (SR Linux) answer every Get at the root, with the requested
                # container inside the JSON. Key it by that container, or the answers to
                # /system and /interface would overwrite each other.
                for k, v in value.items():
                    out["/" + strip_module(k)] = v
            else:
                out[to_text(path)] = value
    return out


async def capabilities(target: Target, timeout: float = 10) -> list[str]:
    """The device's supported encodings; succeeds only once its gNMI server is up."""
    async with await make_channel(target) as channel:
        stub = gnmi_pb2_grpc.gNMIStub(channel)
        resp = await stub.Capabilities(
            gnmi_pb2.CapabilityRequest(), metadata=metadata(target), timeout=timeout
        )
    known = set(gnmi_pb2.Encoding.values())
    # Devices may list vendor encodings the gNMI spec does not define: report their numbers.
    return [
        gnmi_pb2.Encoding.Name(e) if e in known else f"vendor-{e}" for e in resp.supported_encodings
    ]


async def wait_ready(targets: list[Target], timeout: float) -> dict[str, list[str]]:
    """Wait until every target answers Capabilities (devices booting). Raises on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    ready: dict[str, list[str]] = {}
    last: dict[str, str] = {}
    while len(ready) < len(targets):
        for t in targets:
            if t.device_id in ready:
                continue
            try:
                ready[t.device_id] = await capabilities(t)
            except (grpc.aio.AioRpcError, OSError) as e:
                last[t.device_id] = str(e)[:200]
        if len(ready) < len(targets):
            if loop.time() > deadline:
                raise TimeoutError(f"not ready: {last}")
            await asyncio.sleep(2)
    return ready
