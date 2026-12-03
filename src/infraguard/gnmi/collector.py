"""One long-lived gNMI Subscribe stream per device, kept alive through failures.

The session loop (ADR-016):

1. Connect and send one ``SubscribeRequest`` (STREAM mode: SAMPLE for counters and gauges,
   ON_CHANGE for interface status and boot time).
2. Read responses, map them to telemetry events and hand them to the sink. The first
   response proves the device is talking, so the backoff resets.
3. If nothing arrives for ``stale_after`` (three sample intervals by default), the stream is
   *stale*: the connection may look fine, but the device stopped sending. Cancel and
   reconnect, and say so in the target's status.
4. On any other failure, wait a full-jitter backoff (1 s doubling to 60 s) and go to 1.
5. If the device rejects the credentials, do **not** retry quickly: a collector hammering a
   device with a wrong password locks the account for everyone. Wait ``auth_retry_after``
   (15 min), and stop after ``max_auth_failures`` (3) rejections in a row until restarted.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum

import grpc
from prometheus_client import Counter, Gauge
from pygnmi.spec.v080 import gnmi_pb2, gnmi_pb2_grpc

from infraguard.gnmi.client import AUTH_CODES, make_channel, metadata
from infraguard.gnmi.mapping import Mapper, Mode
from infraguard.gnmi.paths import to_proto
from infraguard.gnmi.target import Backoff, Target
from infraguard.schemas import TelemetryEvent

log = logging.getLogger(__name__)

UPDATES = Counter("infraguard_gnmi_updates_total", "Subscribe responses received", ["target"])
EVENTS = Counter("infraguard_gnmi_events_total", "Telemetry events produced", ["target"])
RECONNECTS = Counter("infraguard_gnmi_reconnects_total", "Stream (re)connect attempts", ["target"])
STALE = Counter("infraguard_gnmi_stale_total", "Streams declared stale", ["target"])
AUTH_FAILURES = Counter(
    "infraguard_gnmi_auth_failures_total", "Credentials rejected by the device", ["target"]
)
STATE = Gauge(
    "infraguard_gnmi_target_state", "1 for the target's current state", ["target", "state"]
)
LAST_UPDATE = Gauge(
    "infraguard_gnmi_last_update_timestamp_seconds", "Wall time of the last response", ["target"]
)


class TargetState(StrEnum):
    CONNECTING = "connecting"
    STREAMING = "streaming"
    BACKOFF = "backoff"
    STALE = "stale"
    AUTH_FAILED = "auth_failed"  # stopped retrying: needs new credentials and a restart
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class TargetStatus:
    device_id: str
    address: str
    state: TargetState
    last_update: datetime | None = None
    connected_since: datetime | None = None
    attempts: int = 0
    consecutive_failures: int = 0
    auth_failures: int = 0
    last_auth_failure: datetime | None = None
    stale_count: int = 0
    last_error: str | None = None


Sink = Callable[[list[TelemetryEvent]], None]
StatusHook = Callable[[TargetStatus], Awaitable[None] | None]


class _StaleError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SessionConfig:
    sample_interval: float = 10.0
    stale_after: float | None = None  # default: 3 x sample_interval
    backoff_base: float = 1.0
    backoff_cap: float = 60.0
    auth_retry_after: float = 900.0
    max_auth_failures: int = 3
    encoding: int = gnmi_pb2.Encoding.JSON_IETF

    @property
    def stale_timeout(self) -> float:
        return self.stale_after if self.stale_after is not None else 3 * self.sample_interval


def subscribe_request(target: Target, cfg: SessionConfig) -> gnmi_pb2.SubscribeRequest:
    subs = []
    for s in target.profile.subscriptions:
        if s.mode is Mode.SAMPLE:
            subs.append(
                gnmi_pb2.Subscription(
                    path=to_proto(s.path),
                    mode=gnmi_pb2.SubscriptionMode.SAMPLE,
                    sample_interval=int(cfg.sample_interval * 1e9),
                )
            )
        else:
            subs.append(
                gnmi_pb2.Subscription(
                    path=to_proto(s.path), mode=gnmi_pb2.SubscriptionMode.ON_CHANGE
                )
            )
    return gnmi_pb2.SubscribeRequest(
        subscribe=gnmi_pb2.SubscriptionList(
            subscription=subs,
            mode=gnmi_pb2.SubscriptionList.Mode.STREAM,
            encoding=cfg.encoding,
        )
    )


class Session:
    def __init__(
        self,
        target: Target,
        sink: Sink,
        cfg: SessionConfig = SessionConfig(),
        *,
        on_status: StatusHook | None = None,
        backoff: Backoff | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.target = target
        self.sink = sink
        self.cfg = cfg
        self.on_status = on_status
        self.backoff = backoff or Backoff(cfg.backoff_base, cfg.backoff_cap)
        self.sleep = sleep
        self.mapper = Mapper(target.profile, target.device_id, target.site_id)
        self.status = TargetStatus(target.device_id, target.address, TargetState.CONNECTING)
        self.events_out = 0
        self._stop = asyncio.Event()
        self._call: grpc.aio.StreamStreamCall | None = None

    def stop(self) -> None:
        self._stop.set()
        if self._call is not None:
            self._call.cancel()  # interrupts a read that is waiting for the next sample

    async def _set(self, **changes: object) -> None:
        old = self.status.state
        self.status = replace(self.status, **changes)  # type: ignore[arg-type]
        name = self.target.device_id
        if self.status.state != old:
            STATE.labels(name, str(old)).set(0)
            STATE.labels(name, str(self.status.state)).set(1)
            log.info("%s: %s -> %s", name, old, self.status.state)
        if self.on_status is not None:
            res = self.on_status(self.status)
            if res is not None:
                await res

    async def run(self) -> None:
        name = self.target.device_id
        while not self._stop.is_set():
            RECONNECTS.labels(name).inc()
            await self._set(
                state=TargetState.CONNECTING,
                attempts=self.status.attempts + 1,
                connected_since=None,
            )
            delay: float
            try:
                await self._stream_once()
                error = "stream ended by the device"
            except asyncio.CancelledError:
                raise
            except _StaleError:
                STALE.labels(name).inc()
                error = f"no data for {self.cfg.stale_timeout:g} s"
                await self._set(state=TargetState.STALE, stale_count=self.status.stale_count + 1)
            except grpc.aio.AioRpcError as e:
                if e.code() in AUTH_CODES:
                    await self._auth_failed(e)
                    if self.status.state is TargetState.AUTH_FAILED:
                        return
                    continue
                error = f"{e.code().name}: {e.details()}"
            except OSError as e:  # e.g. fetching a TLS certificate from an unreachable host
                error = f"{type(e).__name__}: {e}"
            if self._stop.is_set():
                break
            delay = self.backoff.next()
            await self._set(
                state=TargetState.BACKOFF,
                consecutive_failures=self.status.consecutive_failures + 1,
                last_error=error,
            )
            await self._wait(delay)
        await self._set(state=TargetState.STOPPED)

    async def _wait(self, seconds: float) -> None:
        stopper = asyncio.ensure_future(self._stop.wait())
        sleeper = asyncio.ensure_future(self.sleep(seconds))
        await asyncio.wait({stopper, sleeper}, return_when=asyncio.FIRST_COMPLETED)
        for f in (stopper, sleeper):
            f.cancel()

    async def _auth_failed(self, e: grpc.aio.AioRpcError) -> None:
        AUTH_FAILURES.labels(self.target.device_id).inc()
        n = self.status.auth_failures + 1
        error = f"{e.code().name}: credentials rejected"
        if n >= self.cfg.max_auth_failures:
            await self._set(
                state=TargetState.AUTH_FAILED,
                auth_failures=n,
                last_auth_failure=datetime.now(UTC),
                last_error=error,
            )
            log.error(
                "%s rejected the credentials %d times; not retrying (fix them and restart)",
                self.target.device_id,
                n,
            )
            return
        await self._set(
            state=TargetState.BACKOFF,
            auth_failures=n,
            last_auth_failure=datetime.now(UTC),
            last_error=error,
        )
        await self._wait(self.cfg.auth_retry_after)

    async def _stream_once(self) -> None:
        request = subscribe_request(self.target, self.cfg)
        done = asyncio.Event()

        async def requests() -> AsyncIterator[gnmi_pb2.SubscribeRequest]:
            yield request
            await done.wait()  # keep our side open: some devices end the stream on half-close

        name = self.target.device_id
        async with await make_channel(self.target) as channel:
            stub = gnmi_pb2_grpc.gNMIStub(channel)
            call = stub.Subscribe(requests(), metadata=metadata(self.target))
            self._call = call
            try:
                while not self._stop.is_set():
                    try:
                        resp = await asyncio.wait_for(call.read(), self.cfg.stale_timeout)
                    except TimeoutError as e:
                        raise _StaleError from e
                    except asyncio.CancelledError:
                        if self._stop.is_set():  # our own stop() cancelled the call
                            return
                        raise
                    if resp is grpc.aio.EOF:
                        return
                    now = datetime.now(UTC)
                    UPDATES.labels(name).inc()
                    LAST_UPDATE.labels(name).set(time.time())
                    if self.status.state is not TargetState.STREAMING:
                        self.backoff.reset()
                        await self._set(
                            state=TargetState.STREAMING,
                            connected_since=now,
                            last_update=now,
                            consecutive_failures=0,
                            auth_failures=0,
                            last_error=None,
                        )
                    else:
                        self.status = replace(self.status, last_update=now)
                    if resp.HasField("update"):
                        events = self.mapper.notification(resp.update, now)
                        if events:
                            self.events_out += len(events)
                            EVENTS.labels(name).inc(len(events))
                            self.sink(events)
            finally:
                self._call = None
                done.set()
                call.cancel()


async def run_sessions(sessions: list[Session]) -> None:
    async with asyncio.TaskGroup() as tg:
        for s in sessions:
            tg.create_task(s.run(), name=f"gnmi:{s.target.device_id}")
