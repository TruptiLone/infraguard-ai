"""Per-sample features and 1-minute rollups written by the Spark job (M3).

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE features (
            event_time       timestamptz      NOT NULL,
            feature_id       text             NOT NULL,
            source_event_id  text             NOT NULL,
            device_id        text             NOT NULL,
            component_id     text,
            metric_name      text             NOT NULL,
            value            double precision,
            ewma             double precision,
            ewm_std          double precision,
            zscore           double precision,
            flags            text[]           NOT NULL DEFAULT '{}',
            feature_version  smallint         NOT NULL,
            computed_at      timestamptz      NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("SELECT create_hypertable('features', by_range('event_time', INTERVAL '1 day'))")
    op.execute("CREATE UNIQUE INDEX features_id_uq ON features (feature_id, event_time)")
    op.execute(
        "CREATE INDEX features_device_metric_time_idx "
        "ON features (device_id, metric_name, event_time DESC)"
    )
    op.execute(
        """
        CREATE TABLE metrics_1m (
            bucket        timestamptz      NOT NULL,
            device_id     text             NOT NULL,
            component_id  text             NOT NULL DEFAULT '',
            metric_name   text             NOT NULL,
            samples       integer          NOT NULL,
            avg_value     double precision,
            min_value     double precision,
            max_value     double precision,
            PRIMARY KEY (device_id, component_id, metric_name, bucket)
        )
        """
    )
    op.execute("SELECT create_hypertable('metrics_1m', by_range('bucket', INTERVAL '7 days'))")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS metrics_1m")
    op.execute("DROP TABLE IF EXISTS features")
