"""PostgreSQL connection helpers (psycopg 3)."""

from __future__ import annotations

import psycopg
from psycopg_pool import ConnectionPool

from infraguard.common.settings import Settings


def _kwargs(settings: Settings) -> dict[str, str]:
    password = settings.database_password.get_secret_value()
    return {"password": password} if password else {}


def connect(settings: Settings) -> psycopg.Connection[tuple[object, ...]]:
    password = settings.database_password.get_secret_value() or None
    return psycopg.connect(settings.database_url, password=password, autocommit=True)


def make_pool(settings: Settings, *, min_size: int = 1, max_size: int = 10) -> ConnectionPool:
    return ConnectionPool(
        settings.database_url,
        kwargs=_kwargs(settings),
        min_size=min_size,
        max_size=max_size,
        open=True,
    )
