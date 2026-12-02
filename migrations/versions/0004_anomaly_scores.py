"""Per-interface anomaly scores written by the M5 batch scorer.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE anomaly_scores (
            bucket         timestamptz      NOT NULL,
            device_id      text             NOT NULL,
            component_id   text             NOT NULL,
            detector       text             NOT NULL,
            model_version  text,
            score          double precision,
            is_anomaly     boolean          NOT NULL,
            scored_at      timestamptz      NOT NULL DEFAULT now(),
            PRIMARY KEY (device_id, component_id, detector, bucket)
        )
        """
    )
    op.execute("SELECT create_hypertable('anomaly_scores', by_range('bucket', INTERVAL '1 day'))")
    op.execute(
        "CREATE INDEX anomaly_scores_open_idx ON anomaly_scores (bucket DESC) WHERE is_anomaly"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS anomaly_scores")
