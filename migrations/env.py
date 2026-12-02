"""Alembic environment: URL comes from INFRAGUARD_* settings, never from alembic.ini."""

from alembic import context
from sqlalchemy import create_engine

from infraguard.common.settings import Settings

url = context.config.attributes.get("url") or Settings().sqlalchemy_url()


def run_migrations_offline() -> None:
    context.configure(url=url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
