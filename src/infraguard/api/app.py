"""FastAPI application factory.

Every query is bounded: time ranges have a maximum width and results a maximum row count,
so one careless request cannot scan the whole hypertable.
"""

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from infraguard import __version__
from infraguard.api.models import (
    ConfigChange,
    Device,
    DeviceConfigStatus,
    DeviceHealth,
    DeviceList,
    FleetHealth,
    FleetHealthItem,
    HealthTransition,
    IncidentAction,
    IncidentAlert,
    IncidentDetail,
    IncidentList,
    IncidentSummary,
    MetricPoint,
    MetricSeries,
    SecurityFinding,
    SecurityFindingList,
)
from infraguard.common.settings import Settings
from infraguard.security.diff import diff

STALE_AFTER = timedelta(seconds=60)

REQUESTS = Counter("infraguard_api_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram(
    "infraguard_api_request_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
STATE_ORDER = {"fault_detected": 0, "degraded": 1, "unknown": 2, "healthy": 3}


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

    @app.middleware("http")
    async def prometheus_metrics(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Label by route template ("/api/v1/devices/{device_id}/metrics"), never the raw
            # path: one label value per device would explode the metric's cardinality.
            route = request.scope.get("route")
            template = getattr(route, "path", "unmatched")
            if template != "/metrics":
                REQUESTS.labels(request.method, template, str(status)).inc()
                LATENCY.labels(request.method, template).observe(time.perf_counter() - started)

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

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
                "SELECT d.device_id, d.site_id, d.first_seen, d.last_seen, d.last_boot_id, "
                "h.state AS health FROM devices d LEFT JOIN device_health h USING (device_id) "
                "WHERE (%(cursor)s::text IS NULL OR d.device_id > %(cursor)s) "
                "ORDER BY d.device_id LIMIT %(limit)s",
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

    @app.get("/api/v1/devices/{device_id}/health")
    def device_health(
        device_id: str,
        p: PoolDep,
        transitions: Annotated[int, Query(ge=0, le=500)] = 20,
    ) -> DeviceHealth:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT device_id, state, since, reasons, evaluated_at FROM device_health "
                "WHERE device_id = %s",
                (device_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(404, f"no health state for {device_id}")
            cur.execute(
                "SELECT at, from_state, to_state, reasons FROM device_health_transitions "
                "WHERE device_id = %s ORDER BY at DESC LIMIT %s",
                (device_id, transitions),
            )
            history = [HealthTransition(**r) for r in cur.fetchall()]
        return DeviceHealth(**row, transitions=history)

    @app.get("/api/v1/health")
    def fleet_health(p: PoolDep) -> FleetHealth:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT device_id, state, since, reasons FROM device_health")
            rows = cur.fetchall()
        counts = {s: 0 for s in STATE_ORDER}
        for r in rows:
            counts[r["state"]] += 1
        attention = sorted(
            (r for r in rows if r["state"] != "healthy"),
            key=lambda r: (STATE_ORDER[r["state"]], r["since"], r["device_id"]),
        )
        return FleetHealth(counts=counts, attention=[FleetHealthItem(**r) for r in attention])

    @app.get("/api/v1/incidents")
    def list_incidents(
        p: PoolDep,
        state: Annotated[str | None, Query(pattern="^(open|resolved|merged)$")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> IncidentList:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT incident_id, state, root_device, first_seen, last_seen, resolved_at, "
                "merged_into, devices, alert_count FROM incidents "
                "WHERE %(state)s::text IS NULL OR state = %(state)s "
                "ORDER BY last_seen DESC, incident_id LIMIT %(limit)s",
                {"state": state, "limit": limit},
            )
            return IncidentList(items=[IncidentSummary(**r) for r in cur.fetchall()])

    @app.get("/api/v1/incidents/{incident_id}")
    def incident(incident_id: str, p: PoolDep) -> IncidentDetail:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT incident_id, state, root_device, first_seen, last_seen, resolved_at, "
                "merged_into, devices, alert_count FROM incidents WHERE incident_id = %s",
                (incident_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(404, f"no incident {incident_id}")
            cur.execute(
                "SELECT alert_id, device_id, component_id, kind, at, detail FROM incident_alerts "
                "WHERE incident_id = %s ORDER BY at, alert_id LIMIT 1000",
                (incident_id,),
            )
            alerts = [IncidentAlert(**r) for r in cur.fetchall()]
            cur.execute(
                "SELECT at, actor, action, detail FROM incident_actions "
                "WHERE incident_id = %s ORDER BY at, id LIMIT 1000",
                (incident_id,),
            )
            actions = [IncidentAction(**r) for r in cur.fetchall()]
        return IncidentDetail(**row, alerts=alerts, actions=actions)

    @app.get("/api/v1/security/findings")
    def security_findings(
        p: PoolDep,
        state: Annotated[str | None, Query(pattern="^(open|resolved)$")] = "open",
        severity: Annotated[str | None, Query(pattern="^(info|low|medium|high)$")] = None,
        device_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> SecurityFindingList:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT finding_id, device_id, kind, rule, severity, state, first_seen, "
                "last_seen, resolved_at, occurrences, summary, detail FROM security_findings "
                "WHERE (%(state)s::text IS NULL OR state = %(state)s) "
                "AND (%(sev)s::text IS NULL OR severity = %(sev)s) "
                "AND (%(dev)s::text IS NULL OR device_id = %(dev)s) "
                "ORDER BY array_position(ARRAY['high','medium','low','info'], severity), "
                "last_seen DESC, finding_id LIMIT %(limit)s",
                {"state": state, "sev": severity, "dev": device_id, "limit": limit},
            )
            return SecurityFindingList(items=[SecurityFinding(**r) for r in cur.fetchall()])

    @app.get("/api/v1/devices/{device_id}/config")
    def device_config(device_id: str, p: PoolDep) -> DeviceConfigStatus:
        with p.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT taken_at, config_hash, config FROM config_snapshots "
                "WHERE device_id = %s ORDER BY taken_at DESC LIMIT 1",
                (device_id,),
            )
            snap = cur.fetchone()
            cur.execute(
                "SELECT config_hash, approved_by, approved_at FROM config_baselines "
                "WHERE device_id = %s",
                (device_id,),
            )
            base = cur.fetchone()
            if snap is None and base is None:
                raise HTTPException(404, f"no configuration snapshot for {device_id}")
            changes: list[ConfigChange] = []
            if snap is not None and base is not None and snap["config_hash"] != base["config_hash"]:
                cur.execute(
                    "SELECT config FROM config_snapshots WHERE device_id = %s "
                    "AND config_hash = %s ORDER BY taken_at DESC LIMIT 1",
                    (device_id, base["config_hash"]),
                )
                row = cur.fetchone()
                old = row["config"] if row else {}
                changes = [ConfigChange(**asdict(c)) for c in diff(old, snap["config"])[:200]]
        return DeviceConfigStatus(
            device_id=device_id,
            snapshot_hash=snap["config_hash"] if snap else None,
            snapshot_at=snap["taken_at"] if snap else None,
            baseline_hash=base["config_hash"] if base else None,
            approved_by=base["approved_by"] if base else None,
            approved_at=base["approved_at"] if base else None,
            matches_baseline=(
                snap["config_hash"] == base["config_hash"] if snap and base else None
            ),
            changes=changes,
        )

    return app
