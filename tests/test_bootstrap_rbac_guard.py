"""Unit tests for the fail-closed Production RBAC startup guard in core/bootstrap.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("ENVIRONMENT", "ENV", "APP_ENV", "AGENT_ALLOW_PROD_SEED"):
        monkeypatch.delenv(key, raising=False)


def test_should_seed_rbac_blocks_strict_production_without_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strict production fails closed unless AGENT_ALLOW_PROD_SEED=1 is set."""
    from core.bootstrap import _should_seed_rbac_at_startup

    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert _should_seed_rbac_at_startup() is False


def test_should_seed_rbac_allows_strict_production_with_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Strict production permits startup seeding only when AGENT_ALLOW_PROD_SEED=1."""
    from core.bootstrap import _should_seed_rbac_at_startup

    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("AGENT_ALLOW_PROD_SEED", "1")
    assert _should_seed_rbac_at_startup() is True


def test_should_seed_rbac_allows_staging_without_prod_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Staging preserves automatic idempotent startup RBAC seeding."""
    from core.bootstrap import _should_seed_rbac_at_startup

    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "staging")
    assert _should_seed_rbac_at_startup() is True


def test_should_seed_rbac_fails_closed_on_contradictory_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contradictory environment settings resolve as strict production (fail-closed)."""
    from core.bootstrap import _should_seed_rbac_at_startup

    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "development")
    assert _should_seed_rbac_at_startup() is False


@pytest.mark.asyncio
async def test_lifespan_skips_rbac_seed_in_production_and_runs_in_staging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """lifespan() skips ensure_default_rbac in production without flag and executes it in staging."""
    import core.bootstrap as bootstrap_mod

    seed_mock = AsyncMock(return_value={})
    monkeypatch.setattr("scripts.seed_rbac.ensure_default_rbac", seed_mock)
    monkeypatch.setattr(bootstrap_mod, "_validate_environment", lambda: None)
    monkeypatch.setattr("api.database.init_db", AsyncMock(return_value=None))
    monkeypatch.setattr("api.database.close_db", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "api.kill_switch_store.rehydrate_kill_switches_from_durable_store",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(bootstrap_mod, "_initialize_cache_with_retry", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr("scripts.maintenance.verify_agents.verify_agent_registry", lambda fail_loudly=True: True)
    monkeypatch.setattr("integrations.aclose_all", AsyncMock(return_value=None))

    fake_session = MagicMock()

    @asynccontextmanager
    async def _fake_begin():
        yield

    fake_session.begin = _fake_begin

    @asynccontextmanager
    async def _fake_async_session():
        yield fake_session

    monkeypatch.setattr("api.database.async_session", _fake_async_session)

    # 1. Production without AGENT_ALLOW_PROD_SEED=1 -> skipped
    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    async with bootstrap_mod.lifespan(MagicMock()):
        pass
    assert seed_mock.await_count == 0

    # 2. Staging without AGENT_ALLOW_PROD_SEED -> executed
    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "staging")
    async with bootstrap_mod.lifespan(MagicMock()):
        pass
    assert seed_mock.await_count == 1
