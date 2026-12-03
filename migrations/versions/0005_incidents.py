"""Incidents from the correlator (M7) and an append-only log of what was done about them.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE incidents (
            incident_id   text        PRIMARY KEY,
            state         text        NOT NULL CHECK (state IN ('open', 'resolved', 'merged')),
            root_device   text,
            first_seen    timestamptz NOT NULL,
            last_seen     timestamptz NOT NULL,
            resolved_at   timestamptz,
            merged_into   text,
            devices       text[]      NOT NULL DEFAULT '{}',
            alert_count   integer     NOT NULL DEFAULT 0,
            updated_at    timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX incidents_state_seen_idx ON incidents (state, last_seen DESC)")
    op.execute(
        """
        CREATE TABLE incident_alerts (
            incident_id   text        NOT NULL REFERENCES incidents ON DELETE CASCADE,
            alert_id      text        NOT NULL,
            device_id     text        NOT NULL,
            component_id  text,
            kind          text        NOT NULL,
            at            timestamptz NOT NULL,
            detail        text        NOT NULL DEFAULT '',
            PRIMARY KEY (incident_id, alert_id)
        )
        """
    )
    # Audit log for incident workflows (ADR-015): proposals, approvals, actions, verification.
    # Rows are only ever inserted.
    op.execute(
        """
        CREATE TABLE incident_actions (
            id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            incident_id   text        NOT NULL,
            at            timestamptz NOT NULL DEFAULT now(),
            actor         text        NOT NULL,
            action        text        NOT NULL,
            detail        jsonb       NOT NULL DEFAULT '{}'
        )
        """
    )
    op.execute("CREATE INDEX incident_actions_incident_idx ON incident_actions (incident_id, at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS incident_actions")
    op.execute("DROP TABLE IF EXISTS incident_alerts")
    op.execute("DROP TABLE IF EXISTS incidents")
