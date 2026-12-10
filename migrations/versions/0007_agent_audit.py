"""Agent audit log (M11): append-only and hash-chained.

Every step of an agent run (each tool call, each report, each proposal, each human decision)
is one row. Each row stores the SHA-256 of its own content plus the previous row's hash in the
same run, so editing or deleting a past row breaks the chain and ``verify`` finds it. Triggers
refuse UPDATE and DELETE outright; the chain also catches changes made around the triggers
(for example by a superuser who disables them).

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE agent_audit (
            id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id     text        NOT NULL,
            seq        integer     NOT NULL,
            at         timestamptz NOT NULL DEFAULT now(),
            actor      text        NOT NULL,
            action     text        NOT NULL,
            detail     jsonb       NOT NULL DEFAULT '{}',
            prev_hash  text        NOT NULL,
            hash       text        NOT NULL,
            UNIQUE (run_id, seq)
        )
        """
    )
    op.execute(
        """
        CREATE FUNCTION agent_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'agent_audit is append-only (% refused)', TG_OP;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER agent_audit_no_update BEFORE UPDATE OR DELETE ON agent_audit "
        "FOR EACH ROW EXECUTE FUNCTION agent_audit_append_only()"
    )
    op.execute(
        "CREATE TRIGGER agent_audit_no_truncate BEFORE TRUNCATE ON agent_audit "
        "FOR EACH STATEMENT EXECUTE FUNCTION agent_audit_append_only()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent_audit")
    op.execute("DROP FUNCTION IF EXISTS agent_audit_append_only()")
