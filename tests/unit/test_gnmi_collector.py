"""The collector against a real gRPC server on localhost: the failure modes of ADR-016.

No Docker needed: the lab device is an in-process gNMI server. Intervals are shortened
(0.1 s samples, 0.5 s stale timeout) so each test takes about a second.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import grpc
import pytest
import pytest_asyncio
from pydantic import SecretStr

from infraguard.gnmi.client import get_config
from infraguard.gnmi.collector import Session, SessionConfig, TargetState
from infraguard.gnmi.labdevice import LabDevice, self_signed_cert, serve
from infraguard.gnmi.paths import parse
from infraguard.gnmi.target import Backoff, Target
from infraguard.schemas import TelemetryEvent

pytestmark = pytest.mark.asyncio

FAST = SessionConfig(
    sample_interval=0.1, stale_after=0.5, backoff_base=0.05, backoff_cap=0.2, auth_retry_after=0.05
)


async def until(cond: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


class Lab:
    def __init__(self, tls: tuple[bytes, bytes] | None = None) -> None:
        self.device = LabDevice("leaf-01", ["Ethernet1", "Ethernet2"], password="pw")
        self.tls = tls
        self.server: grpc.aio.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server, self.port = await serve(self.device, self.port, tls=self.tls)

    async def stop(self) -> None:
        assert self.server is not None
        await self.server.stop(0)
        self.server = None

    def target(self, password: str = "pw", **kw: object) -> Target:  # noqa: S107 - lab password
        return Target(
            "leaf-01",
            f"localhost:{self.port}",
            password=SecretStr(password),
            **kw,  # type: ignore[arg-type]
        )


@pytest_asyncio.fixture
async def lab() -> AsyncIterator[Lab]:
    lab = Lab()
    await lab.start()
    yield lab
    if lab.server is not None:
        await lab.stop()


class Run:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.task = asyncio.create_task(session.run())

    @property
    def state(self) -> TargetState:
        return self.session.status.state

    async def stop(self) -> None:
        self.session.stop()
        try:
            await asyncio.wait_for(self.task, 2)
        except TimeoutError:
            self.task.cancel()


def start(target: Target, sink: list[TelemetryEvent], cfg: SessionConfig = FAST) -> Run:
    return Run(Session(target, sink.extend, cfg))


async def test_streams_mapped_events_and_never_writes(lab: Lab) -> None:
    events: list[TelemetryEvent] = []
    run = start(lab.target(), events)
    await until(lambda: len({e.event_time for e in events}) >= 3)  # initial sync + 2 samples
    await run.stop()
    names = {e.metric_name for e in events}
    assert {"interface_in_octets", "interface_oper_up", "cpu_utilization"} <= names
    assert all(e.boot_id == f"leaf-01-{lab.device.boot_ns}" for e in events)
    assert run.session.mapper.unknown == {}
    assert lab.device.set_calls == 0  # read-only: Set is never attempted
    assert lab.device.subscribe_calls == 1
    assert run.state is TargetState.STOPPED


async def test_on_change_sends_interface_status_once_per_change(lab: Lab) -> None:
    events: list[TelemetryEvent] = []
    run = start(lab.target(), events)
    await until(lambda: run.state is TargetState.STREAMING)
    lab.device.set_oper("Ethernet2", up=False)
    await asyncio.sleep(0.5)
    await run.stop()
    status = [
        e.value
        for e in events
        if e.metric_name == "interface_oper_up" and e.component_id == "Ethernet2"
    ]
    assert status == [1.0, 0.0]


async def test_stalled_stream_is_detected_and_recovers(lab: Lab) -> None:
    events: list[TelemetryEvent] = []
    run = start(lab.target(), events)
    await until(lambda: run.state is TargetState.STREAMING)
    lab.device.stall()
    await until(lambda: run.session.status.stale_count >= 1)
    assert run.state is not TargetState.STREAMING
    lab.device.stall(False)
    await until(lambda: run.state is TargetState.STREAMING)
    await run.stop()
    assert run.session.status.attempts >= 2


async def test_dropped_stream_reconnects_and_resets_backoff(lab: Lab) -> None:
    events: list[TelemetryEvent] = []
    run = start(lab.target(), events)
    await until(lambda: run.state is TargetState.STREAMING)
    lab.device.drop_streams()
    await until(lambda: run.session.status.attempts >= 2 and run.state is TargetState.STREAMING)
    assert run.session.backoff.attempt == 0
    assert run.session.status.consecutive_failures == 0
    await run.stop()


async def test_device_down_then_back(lab: Lab) -> None:
    events: list[TelemetryEvent] = []
    run = start(lab.target(), events)
    await until(lambda: run.state is TargetState.STREAMING)
    await lab.stop()
    await until(lambda: run.session.status.consecutive_failures >= 3)
    assert run.state in (TargetState.BACKOFF, TargetState.CONNECTING)
    assert "UNAVAILABLE" in (run.session.status.last_error or "")
    await lab.start()  # same port
    await until(lambda: run.state is TargetState.STREAMING)
    await run.stop()


async def test_rejected_credentials_stop_after_three_attempts(lab: Lab) -> None:
    events: list[TelemetryEvent] = []
    run = start(lab.target(password="wrong"), events)
    await asyncio.wait_for(run.task, 5)  # the session gives up by itself
    assert run.state is TargetState.AUTH_FAILED
    assert lab.device.auth_failures == 3
    assert run.session.status.last_auth_failure is not None
    assert events == []


async def test_backoff_waits_grow_while_the_device_is_away(lab: Lab) -> None:
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)
        await asyncio.sleep(0.01)

    await lab.stop()
    session = Session(lab.target(), [].extend, FAST, sleep=record, backoff=Backoff(1, 8))
    task = asyncio.create_task(session.run())
    await until(lambda: len(waits) >= 6)
    session.stop()
    await asyncio.wait_for(task, 2)
    assert all(w <= c for w, c in zip(waits, [1, 2, 4, 8, 8, 8], strict=False))


@pytest.mark.parametrize(
    ("cert_name", "mode", "streams"),
    [
        ("leaf-01.lab", "skip-verify", True),  # lab: trust whatever the device presents
        ("localhost", "tls", True),  # CA pinned and the name matches
        ("leaf-01.lab", "tls", False),  # CA pinned but the name does not match: refuse
    ],
)
async def test_tls_modes(tmp_path: Path, cert_name: str, mode: str, streams: bool) -> None:
    key, cert = self_signed_cert(cert_name)
    lab = Lab(tls=(key, cert))
    await lab.start()
    ca = tmp_path / "ca.pem"
    ca.write_bytes(cert)
    run = start(lab.target(tls=mode, ca_file=str(ca) if mode == "tls" else None), [])
    try:
        if streams:
            await until(lambda: run.state is TargetState.STREAMING)
        else:
            await until(lambda: run.session.status.consecutive_failures >= 2)
            assert run.state is not TargetState.STREAMING
    finally:
        await run.stop()
        await lab.stop()


async def test_get_config_splits_answers_given_at_the_root(lab: Lab) -> None:
    lab.device.root_answers = True
    cfg = await get_config(lab.target(), [parse("/system"), parse("/interfaces")])
    assert sorted(cfg) == ["/interfaces", "/system"]
    assert cfg["/system"]["ssh-server"]["config"]["enable"] is True


async def test_get_config_reads_configuration(lab: Lab) -> None:
    cfg = await get_config(lab.target(), [parse("/system"), parse("/interfaces")])
    assert cfg["/system"]["telnet-server"]["config"]["enable"] is False
    assert [i["name"] for i in cfg["/interfaces"]["interface"]] == ["Ethernet1", "Ethernet2"]
    lab.device.set_config("/system/telnet-server/config/enable", True)
    cfg = await get_config(lab.target(), [parse("/system")])
    assert cfg["/system"]["telnet-server"]["config"]["enable"] is True
    with pytest.raises(grpc.aio.AioRpcError) as e:
        await get_config(lab.target(password="nope"), [parse("/system")])
    assert e.value.code() is grpc.StatusCode.UNAUTHENTICATED
