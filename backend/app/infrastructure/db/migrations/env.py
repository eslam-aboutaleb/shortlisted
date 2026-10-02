"""Alembic environment, async.

The URL always comes from `Settings`, never from `alembic.ini`, so there is one
source of truth for how the application connects. `alembic.ini` holds only a
placeholder.

`compare_type` and `compare_server_default` are on: a migration that silently
misses a column type change is how a schema drifts away from the models.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config.settings import get_settings
from app.infrastructure.db import models  # noqa: F401  (registers every model)
from app.infrastructure.db.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_settings = get_settings()
config.set_main_option("sqlalchemy.url", _settings.database.url)


def _configure(connection: Connection | None = None) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        include_schemas=True,
        # Autogenerate must be able to see the vector and tsvector columns.
        render_as_batch=False,
        version_table_schema=_settings.database.db_schema,
    )


def run_migrations_offline() -> None:
    """Emit SQL without a live connection."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        version_table_schema=_settings.database.db_schema,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    _configure(connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with engine.connect() as connection:
        schema = _settings.database.db_schema
        if schema != "public":
            await connection.execute(
                __import__("sqlalchemy").text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            )
            await connection.commit()
        await connection.run_sync(_do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
