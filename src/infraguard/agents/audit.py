"""Hash-chained, append-only audit log for agent runs (ADR-022).

Think of a bank passbook where every line also carries a fingerprint of the line above it:
rewriting an old line changes its fingerprint, and the next line no longer matches. The
database refuses UPDATE and DELETE (triggers in migration 0007); the chain is the second
lock, which also catches edits made by someone who could switch the triggers off.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

GENESIS = "0" * 64


def entry_hash(run_id: str, seq: int, actor: str, action: str, detail: Any, prev: str) -> str:
    body = json.dumps(
        [run_id, seq, actor, action, detail, prev],
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(body.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class AuditRow:
    run_id: str
    seq: int
    at: datetime
    actor: str
    action: str
    detail: dict[str, Any]
    prev_hash: str
    hash: str


def append(
    conn: psycopg.Connection[Any], run_id: str, actor: str, action: str, detail: dict[str, Any]
) -> str:
    """Append one entry to ``run_id``'s chain and return its hash.

    A transaction-scoped advisory lock per run serialises writers, so two activities of the
    same run cannot both read the same tail and fork the chain.
    """
    # Normalise through JSON first so the hash covers exactly what jsonb will store.
    detail = json.loads(json.dumps(detail, default=str))
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (run_id,))
        tail = conn.execute(
            "SELECT seq, hash FROM agent_audit WHERE run_id = %s ORDER BY seq DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        seq, prev = (tail[0] + 1, tail[1]) if tail else (0, GENESIS)
        h = entry_hash(run_id, seq, actor, action, detail, prev)
        conn.execute(
            "INSERT INTO agent_audit (run_id, seq, actor, action, detail, prev_hash, hash) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (run_id, seq, actor, action, Jsonb(detail), prev, h),
        )
    return h


def read(conn: psycopg.Connection[Any], run_id: str, limit: int = 5000) -> list[AuditRow]:
    rows = conn.execute(
        "SELECT run_id, seq, at, actor, action, detail, prev_hash, hash FROM agent_audit "
        "WHERE run_id = %s ORDER BY seq LIMIT %s",
        (run_id, limit),
    ).fetchall()
    return [AuditRow(*r) for r in rows]


def verify(rows: list[AuditRow]) -> int | None:
    """The ``seq`` of the first entry that breaks the chain, or None if the chain is intact."""
    prev = GENESIS
    for expected_seq, r in enumerate(rows):
        if r.seq != expected_seq or r.prev_hash != prev:
            return r.seq
        if entry_hash(r.run_id, r.seq, r.actor, r.action, r.detail, r.prev_hash) != r.hash:
            return r.seq
        prev = r.hash
    return None
