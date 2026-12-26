"""
tests/test_staging_database_resolution.py

Targeted tests verifying:
1. Staging canonically resolves STAGING_DATABASE_URL when DATABASE_URL is unset.
2. Alembic migration gate and configuration use the canonical PostgreSQL URL and do not skip migrations.
3. Fail-closed negative enforcement: SQLite, missing credentials, unknown project ref, and production
   project (kuqwgxzkscqqftcrcuqe) are strictly rejected with StagingGuardError.
4. Health /readyz endpoint enforces persistent PostgreSQL and dedicated staging project ref (guunodspzhcxpmdwwyjv).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from api.database import (
    get_canonical_database_url,
    get_raw_canonical_database_url,
)
from api.database_migrations import get_alembic_config
from api.staging_guard import (
    DEFAULT_STAGING_PROJECT_REF,
    PROD_SUPABASE_PROJECT_REF,
    StagingGuardError,
)

_VALID_STAGING_PG_URL = (
    f"postgresql://postgres.{DEFAULT_STAGING_PROJECT_REF}:SuperSecret123"
    f"@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
)
_PROD_PG_URL = (
    f"postgresql://postgres.{PROD_SUPABASE_PROJECT_REF}:SuperSecret123"
    f"@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
)
_UNKNOWN_REF_PG_URL = (
    "postgresql://postgres.abcdef1234567890abcd:SuperSecret123"
    "@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
)


def test_staging_resolves_canonical_pg_url_from_staging_database_url(monkeypatch):
    """When ENVIRONMENT=staging and DATABASE_URL is unset, resolves STAGING_DATABASE_URL canonically."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _VALID_STAGING_PG_URL)

    raw = get_raw_canonical_database_url(validate_staging=True)
    assert raw == _VALID_STAGING_PG_URL

    canonical = get_canonical_database_url(validate_staging=True)
    assert canonical.startswith("postgresql+asyncpg://")
    assert DEFAULT_STAGING_PROJECT_REF in canonical

    cfg = get_alembic_config()
    configured_url = cfg.get_main_option("sqlalchemy.url")
    assert configured_url == canonical


def test_staging_database_resolution_rejects_sqlite(monkeypatch):
    """When ENVIRONMENT=staging, SQLite connection string raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", "sqlite+aiosqlite:///./data/app.db")

    with pytest.raises(StagingGuardError, match="SQLite is strictly forbidden in Staging"):
        get_canonical_database_url(validate_staging=True)

    with pytest.raises(StagingGuardError, match="SQLite is strictly forbidden in Staging"):
        get_alembic_config()


def test_staging_database_resolution_rejects_missing_url(monkeypatch):
    """When ENVIRONMENT=staging and no database URL is set, raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("STAGING_DATABASE_URL", raising=False)

    with pytest.raises(StagingGuardError, match="Missing database configuration"):
        get_canonical_database_url(validate_staging=True)


def test_staging_database_resolution_rejects_production_project(monkeypatch):
    """When ENVIRONMENT=staging and URL targets production project, raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _PROD_PG_URL)

    with pytest.raises(StagingGuardError, match="targets production Supabase instance"):
        get_canonical_database_url(validate_staging=True)

    with pytest.raises(StagingGuardError, match="targets production Supabase instance"):
        get_alembic_config()


def test_staging_database_resolution_rejects_unknown_project(monkeypatch):
    """When ENVIRONMENT=staging and URL targets an unknown project, raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _UNKNOWN_REF_PG_URL)

    with pytest.raises(StagingGuardError, match="does not match expected staging reference"):
        get_canonical_database_url(validate_staging=True)


@pytest.mark.asyncio
async def test_readyz_enforces_staging_pg_and_project_ref(monkeypatch):
    """Verify that readyz fails closed in staging if DB is SQLite or targeting wrong ref."""
    from fastapi import FastAPI

    from api.health import router as health_router

    app = FastAPI()
    app.include_router(health_router)
    client = TestClient(app)

    # 1. SQLite in staging -> HTTP 503, ready=False
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", "sqlite+aiosqlite:///./data/app.db")
    with patch("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "sqlite"})):
        resp = client.get("/readyz")
        assert resp.status_code == 503
        data = resp.json()
        assert data["ready"] is False

    # 2. Production project in staging -> HTTP 503, ready=False
    monkeypatch.setenv("STAGING_DATABASE_URL", _PROD_PG_URL)
    with patch("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"})):
        resp = client.get("/readyz")
        assert resp.status_code == 503
        data = resp.json()
        assert data["ready"] is False

    # 3. Valid Staging PostgreSQL + dedicated project ref -> HTTP 200, ready=True
    monkeypatch.setenv("STAGING_DATABASE_URL", _VALID_STAGING_PG_URL)
    with (
        patch("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"})),
        patch("api.database_migrations.get_current_db_revision_async", AsyncMock(return_value="017_feature_flags")),
        patch("api.database_migrations.get_head_revision", return_value="017_feature_flags"),
        patch("api.feature_flags.is_flags_initialized_from_db", return_value=True),
    ):
        resp = client.get("/readyz")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ready"] is True
        # SECURITY (audit 2026-12): the public /readyz response must NOT
        # disclose the Supabase project ref (infrastructure topology info).
        # The ref is still enforced internally by the staging gate above.
        assert "project_ref" not in data["checks"], (
            "/readyz must not leak the staging project ref publicly"
        )


@pytest.mark.parametrize(
    ("var_name", "var_val"),
    [
        ("ENVIRONMENT", "stagin"),
        ("ENV", "unknown"),
        ("APP_ENV", "stageing"),
    ],
)
def test_unknown_singleton_environment_fails_closed(monkeypatch, var_name: str, var_val: str):
    """Unknown singleton environment values must raise RuntimeError and fail closed."""
    from api.environment import resolve_environment

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv(var_name, var_val)

    with pytest.raises(RuntimeError, match="(Unknown or unapproved environment|Unknown environment)"):
        resolve_environment()

    with pytest.raises(RuntimeError, match="(Unknown or unapproved environment|Unknown environment)"):
        resolve_environment(strict=True)


@pytest.mark.parametrize(
    ("known_var", "known_val", "unknown_var", "unknown_val"),
    [
        ("ENVIRONMENT", "staging", "ENV", "unknown"),
        ("ENVIRONMENT", "development", "APP_ENV", "stagin"),
        ("ENV", "production", "APP_ENV", "stageing"),
    ],
)
def test_unknown_variable_combined_with_recognized_fails_closed(
    monkeypatch, known_var: str, known_val: str, unknown_var: str, unknown_val: str
):
    """Unknown variable combined with recognized variable must raise RuntimeError and fail closed."""
    from api.environment import resolve_environment

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv(known_var, known_val)
    monkeypatch.setenv(unknown_var, unknown_val)

    with pytest.raises(RuntimeError, match="(Contradictory environment configuration|Unknown or unapproved environment)"):
        resolve_environment()


def test_app_env_staging_without_environment(monkeypatch):
    """APP_ENV=staging without ENVIRONMENT or ENV resolves STAGING_DATABASE_URL canonically."""
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("STAGING_DATABASE_URL", _VALID_STAGING_PG_URL)

    raw = get_raw_canonical_database_url(validate_staging=True)
    assert raw == _VALID_STAGING_PG_URL

    canonical = get_canonical_database_url(validate_staging=True)
    assert DEFAULT_STAGING_PROJECT_REF in canonical


@pytest.mark.parametrize("stg_alias", ["stg", "stage"])
def test_environment_stg_and_stage_with_staging_database_url(monkeypatch, stg_alias: str):
    """ENVIRONMENT=stg or stage resolves STAGING_DATABASE_URL canonically."""
    monkeypatch.setenv("ENVIRONMENT", stg_alias)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _VALID_STAGING_PG_URL)

    raw = get_raw_canonical_database_url(validate_staging=True)
    assert raw == _VALID_STAGING_PG_URL

    canonical = get_canonical_database_url(validate_staging=True)
    assert DEFAULT_STAGING_PROJECT_REF in canonical


@pytest.mark.parametrize(
    "env_vars",
    [
        {"ENVIRONMENT": "production", "ENV": "staging"},
        {"ENVIRONMENT": "staging", "APP_ENV": "development"},
    ],
)
def test_contradictory_environments_fail_closed_before_db(monkeypatch, env_vars: dict[str, str]):
    """Contradictory environment configurations must raise RuntimeError before any DB access."""
    from api.environment import resolve_environment

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    for k, v in env_vars.items():
        monkeypatch.setenv(k, v)

    with pytest.raises(RuntimeError, match="Contradictory environment configuration"):
        resolve_environment()


def test_validate_production_config_rejects_unknown_environment(monkeypatch):
    """validate_production_config must raise RuntimeError when environment is unknown."""
    from api.config_prod import validate_production_config

    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "stagin")

    with pytest.raises(RuntimeError, match="(Unknown or unapproved environment|Unknown environment)"):
        validate_production_config()


@pytest.mark.asyncio
async def test_startup_lifespan_aborts_before_db_init_on_invalid_environment(monkeypatch):
    """CRITICAL INTEGRATION ASSERTION:
    When environment resolution fails at startup, prove that database initialization (init_db)
    and migration functions (run_alembic_startup_gate) were NEVER called.
    """
    import importlib
    app_module = importlib.import_module("hf-space.app")

    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "stagin")

    mock_init_db = AsyncMock()
    mock_alembic_gate = AsyncMock()

    with (
        patch("api.database.init_db", mock_init_db),
        patch("api.database_migrations.run_alembic_startup_gate", mock_alembic_gate),
    ):
        with pytest.raises(RuntimeError, match="(Unknown or unapproved environment|Unknown environment)"):
            async with app_module.lifespan(app_module.app):
                pass

        mock_init_db.assert_not_called()
        mock_alembic_gate.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# Mandatory Fresh-Process Subprocess Tests (P0-A Verification)
# ─────────────────────────────────────────────────────────────────────────────

def _run_fresh_process_app_import(
    env_vars: dict[str, str | None],
) -> tuple[int, str, str, int, bool]:
    """Execute python in a fresh subprocess to import hf-space/app.py with environment configured
    BEFORE import, instrumenting sqlalchemy.create_async_engine.

    Returns:
        (returncode, stdout, stderr, engine_call_count, api_database_imported)
    """
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent

    sub_env = dict(os.environ)
    for k in (
        "ENVIRONMENT",
        "ENV",
        "APP_ENV",
        "SPACE_ID",
        "HF_SPACE_ID",
        "DATABASE_URL",
        "STAGING_DATABASE_URL",
        "ALLOW_DEV_ON_HF_SPACE",
        "ALLOW_SQLITE_IN_PROD",
    ):
        sub_env.pop(k, None)

    for k, v in env_vars.items():
        if v is None:
            sub_env.pop(k, None)
        else:
            sub_env[k] = v

    runner_code = (
        "import sys\n"
        "import os\n"
        "engine_calls = 0\n"
        "try:\n"
        "    import sqlalchemy.ext.asyncio as sa_async\n"
        "    orig = sa_async.create_async_engine\n"
        "    def tracked_create_engine(*args, **kwargs):\n"
        "        global engine_calls\n"
        "        engine_calls += 1\n"
        "        return orig(*args, **kwargs)\n"
        "    sa_async.create_async_engine = tracked_create_engine\n"
        "except Exception:\n"
        "    pass\n"
        "import importlib\n"
        "err = None\n"
        "try:\n"
        "    importlib.import_module('hf-space.app')\n"
        "except Exception as exc:\n"
        "    err = exc\n"
        "    sys.stderr.write(f'{type(exc).__name__}: {exc}\\n')\n"
        "db_imported = 'api.database' in sys.modules\n"
        "print(f'ENGINE_CALLS:{engine_calls}')\n"
        "print(f'DB_IMPORTED:{db_imported}')\n"
        "if err is not None:\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n"
    )

    proc = subprocess.run(
        [sys.executable, "-c", runner_code],
        cwd=str(repo_root),
        env=sub_env,
        capture_output=True,
        text=True,
    )

    calls = 0
    db_imported = False
    for line in proc.stdout.splitlines():
        if line.startswith("ENGINE_CALLS:"):
            calls = int(line.split(":", 1)[1].strip())
        elif line.startswith("DB_IMPORTED:"):
            db_imported = line.split(":", 1)[1].strip() == "True"

    return proc.returncode, proc.stdout, proc.stderr, calls, db_imported


@pytest.mark.parametrize(
    "invalid_env_key, invalid_env_val",
    [
        ("ENVIRONMENT", "stagin"),
        ("ENV", "unknown"),
        ("APP_ENV", "stageing"),
    ],
)
def test_fresh_process_unknown_environment_aborts_before_engine(invalid_env_key: str, invalid_env_val: str):
    """P0-A: Unknown environment variable in fresh subprocess aborts before create_async_engine."""
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import({invalid_env_key: invalid_env_val})
    assert code != 0, f"Expected non-zero exit for {invalid_env_key}={invalid_env_val}, got {code}"
    assert calls == 0, f"create_async_engine must NEVER be called, got {calls}"
    assert not db_imported, "api.database must not be imported on invalid environment"


@pytest.mark.parametrize(
    "contradictory_vars",
    [
        {"ENVIRONMENT": "production", "ENV": "staging"},
        {"ENVIRONMENT": "staging", "APP_ENV": "development"},
    ],
)
def test_fresh_process_contradictory_environments_abort_before_engine(contradictory_vars: dict[str, str]):
    """P0-A: Contradictory environment configurations abort in fresh subprocess before engine creation."""
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import(contradictory_vars)
    assert code != 0
    assert calls == 0
    assert not db_imported
    assert "Contradictory" in stderr


def test_fresh_process_hf_space_all_envs_missing_aborts_before_engine():
    """P0-A: On HF Space, missing environment variables must NOT select development/SQLite."""
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import({"SPACE_ID": "bazahmedux/AHMEDETAP"})
    assert code != 0
    assert calls == 0
    assert not db_imported
    assert ("explicit" in stderr.lower() or "deployment" in stderr.lower())


def test_fresh_process_app_env_staging_with_dedicated_pg():
    """P0-A: APP_ENV=staging with dedicated Staging PostgreSQL succeeds."""
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import(
        {"APP_ENV": "staging", "STAGING_DATABASE_URL": _VALID_STAGING_PG_URL}
    )
    assert code == 0, f"Expected success for APP_ENV=staging with valid PG URL, got {code}. Stderr: {stderr}"
    assert db_imported is True


@pytest.mark.parametrize("stg_alias", ["stg", "stage"])
def test_fresh_process_environment_stg_and_stage_with_dedicated_pg(stg_alias: str):
    """P0-A: ENVIRONMENT=stg and ENVIRONMENT=stage succeed with dedicated Staging PostgreSQL."""
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import(
        {"ENVIRONMENT": stg_alias, "STAGING_DATABASE_URL": _VALID_STAGING_PG_URL}
    )
    assert code == 0, f"Expected success for ENVIRONMENT={stg_alias}, got {code}. Stderr: {stderr}"
    assert db_imported is True


def test_fresh_process_production_reference_in_staging_aborts():
    """P0-A: Production database reference presented to Staging aborts before engine creation."""
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import(
        {"ENVIRONMENT": "staging", "STAGING_DATABASE_URL": _PROD_PG_URL}
    )
    assert code != 0
    assert calls == 0
    assert "production" in stderr.lower()


def test_fresh_process_malformed_url_with_password_masks_credentials():
    """P0-A: Malformed database URL with password fails closed and NEVER leaks credentials."""
    malformed_url_with_pass = "postgresql://user:SecretPass123@invalid:notaport/db"
    code, stdout, stderr, calls, db_imported = _run_fresh_process_app_import(
        {"ENVIRONMENT": "staging", "STAGING_DATABASE_URL": malformed_url_with_pass}
    )
    assert code != 0
    assert calls == 0
    assert "SecretPass123" not in stdout, "Password leaked in stdout!"
    assert "SecretPass123" not in stderr, "Password leaked in stderr!"


