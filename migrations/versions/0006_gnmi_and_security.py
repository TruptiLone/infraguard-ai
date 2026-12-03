"""gNMI collection status and configuration security (M8).

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    # One row per device the collector streams from, overwritten as its session changes.
    op.execute(
        """
        CREATE TABLE gnmi_targets (
            device_id            text        PRIMARY KEY,
            address              text        NOT NULL,
            state                text        NOT NULL,
            last_update          timestamptz,
            connected_since      timestamptz,
            attempts             integer     NOT NULL DEFAULT 0,
            consecutive_failures integer     NOT NULL DEFAULT 0,
            auth_failures        integer     NOT NULL DEFAULT 0,
            last_auth_failure    timestamptz,
            stale_count          integer     NOT NULL DEFAULT 0,
            last_error           text,
            updated_at           timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # A new row only when a device's canonical configuration hash changes (ADR-017).
    op.execute(
        """
        CREATE TABLE config_snapshots (
            device_id   text        NOT NULL,
            taken_at    timestamptz NOT NULL,
            config_hash text        NOT NULL,
            config      jsonb       NOT NULL,
            PRIMARY KEY (device_id, taken_at)
        )
        """
    )
    op.execute(
        "CREATE INDEX config_snapshots_hash_idx ON config_snapshots (device_id, config_hash)"
    )
    # The configuration a person approved, per device. Changing it is an explicit act.
    op.execute(
        """
        CREATE TABLE config_baselines (
            device_id   text        PRIMARY KEY,
            config_hash text        NOT NULL,
            approved_by text        NOT NULL,
            approved_at timestamptz NOT NULL DEFAULT now(),
            note        text        NOT NULL DEFAULT ''
        )
        """
    )
    op.execute(
        """
        CREATE TABLE security_findings (
            finding_id  text        PRIMARY KEY,
            device_id   text        NOT NULL,
            kind        text        NOT NULL,
            rule        text        NOT NULL,
            severity    text        NOT NULL CHECK (severity IN ('info', 'low', 'medium', 'high')),
            state       text        NOT NULL CHECK (state IN ('open', 'resolved')),
            first_seen  timestamptz NOT NULL,
            last_seen   timestamptz NOT NULL,
            resolved_at timestamptz,
            occurrences integer     NOT NULL DEFAULT 1,
            summary     text        NOT NULL,
            detail      jsonb       NOT NULL DEFAULT '{}'
        )
        """
    )
    op.execute("CREATE INDEX security_findings_state_idx ON security_findings (state, severity)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS security_findings")
    op.execute("DROP TABLE IF EXISTS config_baselines")
    op.execute("DROP TABLE IF EXISTS config_snapshots")
    op.execute("DROP TABLE IF EXISTS gnmi_targets")
