"""Ambiente do Alembic. Migrações rodam como o papel dono do schema."""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool


def _owner_url() -> str:
    url = context.config.get_main_option("sqlalchemy.url") or os.environ.get(
        "INSERA_DATABASE_OWNER_URL"
    )
    if not url:
        raise RuntimeError("Defina INSERA_DATABASE_OWNER_URL para rodar migrações")
    return url


def run_migrations_offline() -> None:
    context.configure(url=_owner_url(), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_owner_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
