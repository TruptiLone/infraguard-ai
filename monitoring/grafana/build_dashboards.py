"""Generate the Grafana dashboards as JSON (dashboards as code).

Edit this file, then run ``make dashboards``. A unit test fails if the committed JSON is
out of date, so the dashboards in git always match this source.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

OUT = Path(__file__).parent / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
PG = {"type": "grafana-postgresql-datasource", "uid": "timescaledb"}

STATE_COLORS = {
    "healthy": "green",
    "degraded": "orange",
    "fault_detected": "red",
    "unknown": "purple",
}


class Layout:
    """Places panels left to right on Grafana's 24-column grid."""

    def __init__(self) -> None:
        self.x = self.y = self.row_h = 0
        self.next_id = 1

    def place(self, panel: dict[str, Any], w: int, h: int) -> dict[str, Any]:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        panel["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        panel["id"] = self.next_id
        self.next_id += 1
        self.x += w
        self.row_h = max(self.row_h, h)
        return panel


def prom_target(expr: str, legend: str = "", ref: str = "A") -> dict[str, Any]:
    return {"datasource": PROM, "expr": expr, "legendFormat": legend, "refId": ref}


def timeseries(
    title: str,
    targets: list[dict[str, Any]],
    unit: str = "short",
    desc: str = "",
    overrides: list[dict[str, Any]] | None = None,
    soft_max: float | None = None,
) -> dict[str, Any]:
    return {
        "type": "timeseries",
        "title": title,
        "description": desc,
        "datasource": PROM,
        "targets": targets,
        "fieldConfig": {
            "defaults": {"unit": unit, "min": 0, **({"softMax": soft_max} if soft_max else {})},
            "overrides": overrides or [],
        },
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}},
    }


def stat(title: str, expr: str, color: str, unit: str = "short", desc: str = "") -> dict[str, Any]:
    return {
        "type": "stat",
        "title": title,
        "description": desc,
        "datasource": PROM,
        "targets": [prom_target(expr)],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "color": {"mode": "fixed", "fixedColor": color},
            },
            "overrides": [],
        },
        "options": {
            "colorMode": "background",
            "graphMode": "none",
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
        },
    }


def state_mappings() -> list[dict[str, Any]]:
    return [
        {
            "type": "value",
            "options": {
                state: {"color": color, "index": i, "text": state.replace("_", " ")}
                for i, (state, color) in enumerate(STATE_COLORS.items())
            },
        }
    ]


def state_color_overrides() -> list[dict[str, Any]]:
    return [
        {
            "matcher": {"id": "byName", "options": state},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
        }
        for state, color in STATE_COLORS.items()
    ]


def pg_table(title: str, sql: str, desc: str = "") -> dict[str, Any]:
    return {
        "type": "table",
        "title": title,
        "description": desc,
        "datasource": PG,
        "targets": [
            {"datasource": PG, "format": "table", "rawQuery": True, "rawSql": sql, "refId": "A"}
        ],
        "fieldConfig": {
            "defaults": {},
            "overrides": [
                {
                    "matcher": {"id": "byRegexp", "options": "state|to_state"},
                    "properties": [
                        {"id": "mappings", "value": state_mappings()},
                        {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                    ],
                }
            ],
        },
        "options": {"showHeader": True},
    }


def dashboard(uid: str, title: str, panels: list[dict[str, Any]], refresh: str) -> dict[str, Any]:
    return {
        "uid": uid,
        "title": title,
        "tags": ["infraguard"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "editable": False,
        "refresh": refresh,
        "time": {"from": "now-30m", "to": "now"},
        "panels": panels,
    }


def noc() -> dict[str, Any]:
    lay = Layout()
    panels = [
        lay.place(
            stat(f"Devices {s.replace('_', ' ')}", f'infraguard_devices{{state="{s}"}}', c), 6, 4
        )
        for s, c in (
            ("fault_detected", "red"),
            ("degraded", "orange"),
            ("unknown", "purple"),
            ("healthy", "green"),
        )
    ]
    panels.append(
        lay.place(
            pg_table(
                "Devices needing attention",
                "SELECT device_id, state, since, array_to_string(reasons, '; ') AS reasons, "
                "evaluated_at FROM device_health WHERE state <> 'healthy' "
                "ORDER BY CASE state WHEN 'fault_detected' THEN 0 WHEN 'degraded' THEN 1 "
                "ELSE 2 END, since",
                "Every device that is not healthy, worst first. Times are the evaluation clock.",
            ),
            24,
            8,
        )
    )
    panels.append(
        lay.place(
            timeseries(
                "Devices by health state",
                [prom_target("infraguard_devices", "{{state}}")],
                desc="From the health service, evaluated every 10 s.",
                overrides=state_color_overrides(),
            ),
            10,
            8,
        )
    )
    panels.append(
        lay.place(
            pg_table(
                "Recent health transitions",
                "SELECT at, device_id, from_state, to_state, "
                "array_to_string(reasons, '; ') AS reasons "
                "FROM device_health_transitions ORDER BY at DESC LIMIT 50",
            ),
            14,
            8,
        )
    )
    panels.append(
        lay.place(
            timeseries(
                "Telemetry age of the quietest device",
                [prom_target("infraguard_health_data_age_max_seconds", "max age")],
                unit="s",
                desc="Above the heartbeat timeout (60 s) that device is shown as unknown.",
            ),
            24,
            6,
        )
    )
    return dashboard("infraguard-noc", "InfraGuard NOC: fleet health", panels, "10s")


def platform() -> dict[str, Any]:
    lay = Layout()
    q = "histogram_quantile({q}, sum by (le) (rate({m}_bucket[5m])))"
    panels = [
        lay.place(
            timeseries(
                "Ingest throughput",
                [
                    prom_target(
                        'sum(rate(infraguard_ingest_messages_total{outcome="valid"}[1m]))',
                        "valid",
                    ),
                    prom_target(
                        'sum(rate(infraguard_ingest_messages_total{outcome="invalid"}[1m]))',
                        "invalid (to DLQ)",
                        "B",
                    ),
                ],
                unit="ops",
            ),
            12,
            8,
        ),
        lay.place(
            timeseries(
                "Consumer lag",
                [prom_target("infraguard_ingest_consumer_lag_messages", "messages behind")],
                desc="Log end offset minus our position, all partitions. Growing = falling behind.",
            ),
            12,
            8,
        ),
        lay.place(
            timeseries(
                "Invalid event ratio",
                [
                    prom_target(
                        'sum(rate(infraguard_ingest_messages_total{outcome="invalid"}[5m])) / '
                        "clamp_min(sum(rate(infraguard_ingest_messages_total[5m])), 1e-9)",
                        "invalid / all",
                    )
                ],
                unit="percentunit",
                soft_max=0.01,
            ),
            8,
            8,
        ),
        lay.place(
            timeseries(
                "Ingest batch latency",
                [
                    prom_target(q.format(q=0.5, m="infraguard_ingest_batch_seconds"), "p50"),
                    prom_target(q.format(q=0.99, m="infraguard_ingest_batch_seconds"), "p99", "B"),
                ],
                unit="s",
                desc="Poll to offset commit, including the database transaction.",
            ),
            8,
            8,
        ),
        lay.place(
            timeseries(
                "End-to-end freshness",
                [
                    prom_target(q.format(q=0.5, m="infraguard_ingest_event_delay_seconds"), "p50"),
                    prom_target(
                        q.format(q=0.99, m="infraguard_ingest_event_delay_seconds"), "p99", "B"
                    ),
                ],
                unit="s",
                desc="Commit time minus device event time. Dataset replays show their age here.",
            ),
            8,
            8,
        ),
        lay.place(
            timeseries(
                "API requests by route",
                [
                    prom_target(
                        "sum by (route, status) (rate(infraguard_api_requests_total[1m]))",
                        "{{route}} {{status}}",
                    )
                ],
                unit="reqps",
            ),
            12,
            8,
        ),
        lay.place(
            timeseries(
                "API latency p99 by route",
                [
                    prom_target(
                        "histogram_quantile(0.99, sum by (le, route) "
                        "(rate(infraguard_api_request_seconds_bucket[5m])))",
                        "{{route}}",
                    )
                ],
                unit="s",
            ),
            12,
            8,
        ),
        lay.place(
            timeseries(
                "Health evaluation time",
                [prom_target(q.format(q=0.99, m="infraguard_health_evaluation_seconds"), "p99")],
                unit="s",
            ),
            12,
            6,
        ),
        lay.place(
            timeseries(
                "Scrape targets up",
                [prom_target("up", "{{job}}")],
                desc="1 = Prometheus can scrape the service.",
            ),
            12,
            6,
        ),
    ]
    return dashboard("infraguard-platform", "InfraGuard platform: pipeline health", panels, "10s")


def render() -> dict[str, str]:
    return {
        f"{d['uid']}.json": json.dumps(d, indent=2, sort_keys=True) + "\n"
        for d in (noc(), platform())
    }


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, text in render().items():
        (OUT / name).write_text(text)
        print(f"wrote {OUT / name}")


if __name__ == "__main__":
    main()
