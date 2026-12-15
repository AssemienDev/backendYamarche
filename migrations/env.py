"""Environnement Alembic asynchrone.

URL utilisée, par priorité :
1. variable d'environnement `DIRECT_URL` (connexion Neon directe, hors PgBouncer) ;
2. `DATABASE_URL` / `DIRECT_URL` du `.env` applicatif (`app.core.config`) ;
3. `sqlalchemy.url` de `alembic.ini` (dev local Docker).
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from app.core.config import get_settings
from app.core.db import asyncpg_connect_args, normalize_async_url
from app.models import *  # noqa: F403,F401  (import des modèles)
from app.models import Base  # peuple target_metadata
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    raw = os.environ.get("DIRECT_URL") or ""
    if not raw:
        settings = get_settings()
        raw = settings.direct_url or settings.database_url
    if not raw:
        raw = config.get_main_option("sqlalchemy.url", "")
    return normalize_async_url(raw)


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _database_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=asyncpg_connect_args(configuration["sqlalchemy.url"]),
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())
