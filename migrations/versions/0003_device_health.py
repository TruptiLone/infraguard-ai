"""Device health: current state per device and the history of transitions (M4).

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE device_health (
            device_id     text        PRIMARY KEY,
            state         text        NOT NULL
                CHECK (state IN ('unknown', 'healthy', 'degraded', 'fault_detected')),
            since         timestamptz NOT NULL,
            reasons       text[]      NOT NULL DEFAULT '{}',
            evaluated_at  timestamptz NOT NULL,
            clean_streak  integer     NOT NULL DEFAULT 0,
            updated_at    timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE device_health_transitions (
            device_id   text        NOT NULL,
            at          timestamptz NOT NULL,
            from_state  text,
            to_state    text        NOT NULL,
            reasons     text[]      NOT NULL DEFAULT '{}',
            PRIMARY KEY (device_id, at, to_state)
        )
        """
    )
    # The health rules look up one metric across all devices in a recent time window.
    op.execute("CREATE INDEX metrics_metric_time_idx ON metrics (metric_name, event_time DESC)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS metrics_metric_time_idx")
    op.execute("DROP TABLE IF EXISTS device_health_transitions")
    op.execute("DROP TABLE IF EXISTS device_health")
