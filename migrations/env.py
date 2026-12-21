"""
migrations/env.py — Alembic environment configuration for async migrations.

This module configures Alembic to run migrations asynchronously using
``aiosqlite`` as the SQLite driver.  It is designed to work with the
AhmedETAP Engineering Platform's async SQLAlchemy 2.0 stack.

Key features:
* Asynchronous migration execution via ``run_async_migrations``
* Automatic detection of ORM models from ``api.database.Base.metadata``
* SQLite-compatible migration configuration (e.g., ``render_as_batch=True``)
* Support for both online (connected) and offline (SQL-script) migration modes
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from logging.config import fileConfig
from typing import Any

import sqlalchemy as sa
from alembic import context
from alembic.ddl.impl import DefaultImpl
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config


# Ensure alembic_version table is created with VARCHAR(64) to support revision IDs up to 64 chars
def _wide_version_table_impl(
    self,
    *,
    version_table: str,
    version_table_schema: str | None,
    version_table_pk: bool,
    **kw: Any,
) -> sa.Table:
    vt = sa.Table(
        version_table,
        sa.MetaData(),
        sa.Column("version_num", sa.String(64), nullable=False),
        schema=version_table_schema,
    )
    if version_table_pk:
        vt.append_constraint(
            sa.PrimaryKeyConstraint("version_num", name=f"{version_table}_pkc")
        )
    return vt

DefaultImpl.version_table_impl = _wide_version_table_impl

# ---------------------------------------------------------------------------
# Ensure the project root is on ``sys.path`` so that imports like
# ``api.database`` resolve correctly regardless of the working directory.
# ---------------------------------------------------------------------------
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# ---------------------------------------------------------------------------
# Alembic Config object — provides access to values in ``alembic.ini``.
# ---------------------------------------------------------------------------
config = context.config

# ---------------------------------------------------------------------------
# Interpret the config file for Python logging.  This line sets up loggers
# according to the ``[loggers]``, ``[handlers]`` and ``[formatters]``
# sections in ``alembic.ini``.
# ---------------------------------------------------------------------------
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# ---------------------------------------------------------------------------
# Import the shared declarative base so that ``autogenerate`` can detect
# model changes.  This must happen *after* the project root is on the path.
# ---------------------------------------------------------------------------
from api.database import Base, get_canonical_database_url  # noqa: E402

target_metadata = Base.metadata

# ---------------------------------------------------------------------------
# Override the ``sqlalchemy.url`` from ``alembic.ini`` with the canonical
# database URL for the active environment (supporting STAGING_DATABASE_URL
# in staging and validating via api.staging_guard).
# ---------------------------------------------------------------------------
_env_name = (os.getenv("ENVIRONMENT") or os.getenv("ENV") or "").strip().lower()
_database_url: str = get_canonical_database_url(validate_staging=(_env_name == "staging"))

config.set_main_option("sqlalchemy.url", _database_url)


# ---------------------------------------------------------------------------
# Online migration — async engine
# ---------------------------------------------------------------------------


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using an async engine.

    In this mode the engine is connected to the database and migrations
    are executed within a real transaction.  The actual migration work
    is delegated to :func:`_run_async`, which is scheduled on the
    event loop via ``asyncio.run``.
    """

    section = config.get_section(config.config_ini_section, {})
    url = str(section.get("sqlalchemy.url", "")).lower()
    # SECURITY: Space/CI run logs are publicly readable; never echo credentials.
    # Mask the password component of the connection URL before printing.
    masked_url = re.sub(r"://([^:/@]+):[^@/]+@", r"://\1:***@", url)
    print(f"MIGRATIONS ONLINE CONNECTING TO: {masked_url}", flush=True)
    engine_kwargs = {
        "prefix": "sqlalchemy.",
        "poolclass": pool.NullPool,
    }
    if "postgres" in url or "asyncpg" in url:
        engine_kwargs["connect_args"] = {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        }

    connectable = async_engine_from_config(
        section,
        **engine_kwargs,
    )

    asyncio.run(_run_async(connectable))


async def _run_async(connectable) -> None:
    """Coroutine that acquires a connection and runs migrations.

    Args:
        connectable: An :class:`~sqlalchemy.ext.asyncio.AsyncEngine` instance.
    """
    async with connectable.connect() as connection:
        await connection.run_sync(
            _do_run_migrations,
        )
        await connection.commit()

    await connectable.dispose()


def _ensure_alembic_version_capacity(connection: Connection) -> None:
    """Ensure alembic_version.version_num is at least VARCHAR(64) before running migrations."""
    try:
        inspector = sa.inspect(connection)
        tables = inspector.get_table_names()
        if "alembic_version" in tables:
            columns = {c["name"]: c for c in inspector.get_columns("alembic_version")}
            col = columns.get("version_num")
            if col is not None:
                type_obj = col.get("type")
                length = getattr(type_obj, "length", None)
                if length is not None and length < 64:
                    if connection.dialect.name == "postgresql":
                        connection.execute(sa.text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)"))
                    elif connection.dialect.name != "sqlite":
                        connection.execute(sa.text("ALTER TABLE alembic_version MODIFY version_num VARCHAR(64)"))
    except Exception as exc:
        if connection.dialect.name == "postgresql":
            raise RuntimeError(
                f"Failed to ensure alembic_version.version_num capacity of at least VARCHAR(64) on PostgreSQL: {exc}"
            ) from exc
        import logging
        logging.getLogger("alembic.runtime.migration").warning(
            "Could not auto-widen alembic_version on non-PostgreSQL dialect: %s", exc
        )


def _do_run_migrations(connection: Connection) -> None:
    """Synchronous callback executed inside ``run_sync``.

    This is where Alembic's ``MigrationContext`` and ``Operations`` are
    actually instantiated and the migration scripts are applied.

    Args:
        connection: A synchronous :class:`~sqlalchemy.engine.Connection`
            obtained from the async engine via ``run_sync``.
    """
    _ensure_alembic_version_capacity(connection)

    # Detect backend — SQLite needs batch mode (no ALTER TABLE); Postgres
    # supports ALTER natively and batch mode would be unnecessary overhead.
    _is_sqlite = _database_url.startswith("sqlite")
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # SQLite does not support ALTER TABLE directly; Alembic's batch
        # mode recreates the table behind the scenes when ALTER is needed.
        # For PostgreSQL we disable batch mode (it's unnecessary and slower).
        render_as_batch=_is_sqlite,
        # Compare types so that column-type changes are detected by
        # ``autogenerate``.
        compare_type=True,
        # Compare server defaults so that default-value changes are
        # detected by ``autogenerate``.
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


# ---------------------------------------------------------------------------
# Offline migration — SQL script generation
# ---------------------------------------------------------------------------


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL and not an engine.  Calls
    to ``context.execute()`` emit the given string to the script output.
    The generated SQL script can be reviewed before being applied to a
    production database.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
