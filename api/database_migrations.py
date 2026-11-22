"""
api/database_migrations.py — Startup Migration Gate & Schema Health (FIX-27).

Executes `alembic upgrade head` before accepting traffic in FastAPI lifespan.
Guarantees schema synchronization, detects pending migrations, and reports
current vs head revision for zero-drift deployments.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.ddl.impl import DefaultImpl
from alembic.script import ScriptDirectory


# Ensure alembic_version table is created with VARCHAR(64) across all entry points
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

logger = logging.getLogger("api.database_migrations")

_REPO_ROOT = Path(__file__).resolve().parent.parent


def get_alembic_config() -> Config:
    """Create and return an Alembic Config instance pointing to alembic.ini."""
    ini_path = _REPO_ROOT / "alembic.ini"
    if not ini_path.exists():
        raise FileNotFoundError(f"alembic.ini not found at {ini_path}")
    cfg = Config(str(ini_path))
    from api.database import get_canonical_database_url

    db_url = get_canonical_database_url(validate_staging=True)
    if db_url:
        cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def get_head_revision() -> Optional[str]:
    """Get the target head revision ID from migration scripts."""
    try:
        cfg = get_alembic_config()
        script = ScriptDirectory.from_config(cfg)
        return script.get_current_head()
    except Exception as exc:
        logger.warning("Failed to determine Alembic head revision: %s", exc)
        return None


def run_upgrade_head_sync() -> None:
    """Synchronously run alembic upgrade head (must be called outside main event loop)."""
    cfg = get_alembic_config()
    logger.info("Running Alembic startup migration gate: upgrade head...")
    command.upgrade(cfg, "head")
    logger.info("Alembic startup migration gate successfully applied head.")


async def run_alembic_startup_gate() -> None:
    """Enforce Alembic migration gate at application startup.

    Fails closed in production/staging if migrations fail to apply.
    """
    from api.environment import get_environment, is_production_environment

    env = get_environment(default="production", strict=True)
    is_prod = is_production_environment()

    try:
        await asyncio.to_thread(run_upgrade_head_sync)
    except Exception as exc:
        logger.critical("FATAL: Alembic startup migration gate failed: %s", exc)
        if is_prod:
            raise RuntimeError(
                f"Database migration failed at startup (Fail-Closed): {exc}"
            ) from exc
        logger.warning("Database migration failed in %s mode (non-fatal): %s", env, exc)


async def get_current_db_revision_async() -> Optional[str]:
    """Read current revision directly from alembic_version table in the database."""
    try:
        from sqlalchemy import text

        from api.database import engine

        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
            row = result.fetchone()
            if row and row[0]:
                return str(row[0]).strip()
            return None
    except Exception as exc:
        logger.debug("Failed to read alembic_version: %s", exc)
        return None


async def check_schema_health() -> Dict[str, Any]:
    """Return current migration status and head revision."""
    head_rev = get_head_revision()
    current_rev = await get_current_db_revision_async()
    is_synced = bool(current_rev and head_rev and current_rev == head_rev)
    return {
        "status": "synchronized" if is_synced else ("pending" if head_rev else "unknown"),
        "head_revision": head_rev,
        "current_revision": current_rev,
        "synchronized": is_synced,
    }
