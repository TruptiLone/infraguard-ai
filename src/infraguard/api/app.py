"""FastAPI application factory.

Every query is bounded: time ranges have a maximum width and results a maximum row count,
so one careless request cannot scan the whole hypertable.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from infraguard import __version__
from infraguard.api.models import Device, DeviceList, MetricPoint, MetricSeries
from infraguard.common.settings import Settings

STALE_AFTER = timedelta(seconds=60)


def create_app(
    settings: Settings,
    pool_factory: Callable[[Settings], ConnectionPool],
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.pool = pool_factory(settings)
        try:
            yield
        finally:
            app.state.pool.close()

    app = FastAPI(title="InfraGuard AI", version=__version__, lifespan=lifespan)

    def pool(request: Request) -> ConnectionPool:
        p: ConnectionPool = request.app.state.pool
        return p

    PoolDep = Annotated[ConnectionPool, Depends(pool)]  # noqa: N806

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", response_model=None)
    def ready(p: PoolDep) -> dict[str, str] | JSONResponse:
        try:
            with p.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
        except Exception:
            return JSONResponse(
                {"status": "unavailable", "dependency": "database"}, status_code=503
            )
        return {"status": "ok"}

    @app.get("/api/v1/devices")
    def list_devices(
        p: PoolDep,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        cursor: Annotated[str | None, Query(max_length=128)] = None,
    ) -> DeviceList:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT device_id, site_id, first_seen, last_seen, last_boot_id FROM devices "
                "WHERE (%(cursor)s::text IS NULL OR device_id > %(cursor)s) "
                "ORDER BY device_id LIMIT %(limit)s",
                {"cursor": cursor, "limit": limit + 1},
            )
            rows: list[dict[str, Any]] = cur.fetchall()
        now = clock()
        items = [Device(**r, stale=now - r["last_seen"] > STALE_AFTER) for r in rows[:limit]]
        next_cursor = items[-1].device_id if len(rows) > limit else None
        return DeviceList(items=items, next_cursor=next_cursor)

    @app.get("/api/v1/devices/{device_id}/metrics")
    def device_metrics(
        device_id: str,
        p: PoolDep,
        metric: Annotated[str | None, Query(max_length=128)] = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: Annotated[int | None, Query(ge=1)] = None,
    ) -> MetricSeries:
        end = (end or clock()).astimezone(UTC)
        start = (start or end - timedelta(hours=1)).astimezone(UTC)
        if start >= end:
            raise HTTPException(422, "start must be before end")
        if end - start > timedelta(hours=settings.api_max_range_hours):
            raise HTTPException(422, f"range wider than {settings.api_max_range_hours}h")
        cap = min(limit or settings.api_max_limit, settings.api_max_limit)

        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT 1 FROM devices WHERE device_id = %s", (device_id,))
            if cur.fetchone() is None:
                raise HTTPException(404, f"unknown device {device_id}")
            cur.execute(
                "SELECT event_time, component_id, metric_name, value, unit, quality_flags "
                "FROM metrics WHERE device_id = %(d)s "
                "AND (%(m)s::text IS NULL OR metric_name = %(m)s) "
                "AND event_time >= %(s)s AND event_time < %(e)s "
                "ORDER BY event_time, metric_name, component_id LIMIT %(n)s",
                {"d": device_id, "m": metric, "s": start, "e": end, "n": cap + 1},
            )
            rows = cur.fetchall()
        return MetricSeries(
            device_id=device_id,
            start=start,
            end=end,
            points=[MetricPoint(**r) for r in rows[:cap]],
            truncated=len(rows) > cap,
        )

    return app
