"""Devices inventory and metrics hypertable.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    op.execute(
        """
        CREATE TABLE devices (
            device_id    text PRIMARY KEY,
            site_id      text        NOT NULL,
            first_seen   timestamptz NOT NULL,
            last_seen    timestamptz NOT NULL,
            last_boot_id text
        )
        """
    )
    op.execute(
        """
        CREATE TABLE metrics (
            event_time    timestamptz      NOT NULL,
            event_id      text             NOT NULL,
            device_id     text             NOT NULL,
            component_id  text,
            metric_name   text             NOT NULL,
            metric_type   text             NOT NULL CHECK (metric_type IN ('gauge', 'counter')),
            value         double precision,
            unit          text             NOT NULL,
            source        text             NOT NULL,
            boot_id       text,
            quality_flags text[]           NOT NULL DEFAULT '{}',
            ingest_time   timestamptz      NOT NULL DEFAULT now(),
            schema_version smallint        NOT NULL
        )
        """
    )
    # Hypertable: Timescale splits rows into time chunks (1 day here) so recent-data
    # queries touch few chunks and old chunks can be compressed or dropped cheaply.
    op.execute("SELECT create_hypertable('metrics', by_range('event_time', INTERVAL '1 day'))")
    # Idempotency (ADR-003). Timescale requires the time column in unique indexes;
    # event_id already encodes event_time, so this is equivalent to UNIQUE(event_id).
    op.execute("CREATE UNIQUE INDEX metrics_event_uq ON metrics (event_id, event_time)")
    # Serves GET /devices/{id}/metrics?metric=...&start=...&end=...
    op.execute(
        "CREATE INDEX metrics_device_metric_time_idx "
        "ON metrics (device_id, metric_name, event_time DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS metrics")
    op.execute("DROP TABLE IF EXISTS devices")
