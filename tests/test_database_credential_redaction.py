"""
tests/test_database_credential_redaction.py

Regression tests verifying that database URLs and initialization errors
never leak passwords, tokens, or credentials into application logs.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, patch

import pytest

from api.database import init_db, sanitize_database_url_for_logging


def test_sanitize_database_url_masks_password_and_token():
    # 1. PostgreSQL pooler URL with password
    raw_pg = "postgresql+asyncpg://postgres.guunodspzhcxpmdwwyjv:SuperSecretPass999!@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
    sanitized = sanitize_database_url_for_logging(raw_pg)
    assert "SuperSecretPass999!" not in sanitized
    assert "aws-0-eu-central-1.pooler.supabase.com:6543/postgres" in sanitized
    assert "[postgres:***]@" in sanitized

    # 2. SQLite URL with query params or tokens
    raw_sqlite = "sqlite+aiosqlite:///./data/etap_platform.db?token=secretToken123"
    sanitized_sqlite = sanitize_database_url_for_logging(raw_sqlite)
    assert "secretToken123" not in sanitized_sqlite
    assert "sqlite+aiosqlite:///" in sanitized_sqlite
    assert "./data/etap_platform.db" in sanitized_sqlite

    # 3. None or empty
    assert sanitize_database_url_for_logging(None) == "<unset>"
    assert sanitize_database_url_for_logging("") == "<unset>"


@pytest.mark.asyncio
async def test_init_db_failure_redacts_credentials_from_logs(caplog):
    import io

    synthetic_pass = "SyntheticSuperSecretPassword_456XYZ!"
    synthetic_url = f"postgresql+asyncpg://postgres.test_project:{synthetic_pass}@db.test_project.supabase.co:5432/postgres"

    log_stream = io.StringIO()
    stream_handler = logging.StreamHandler(log_stream)
    db_logger = logging.getLogger("api.database")
    original_level = db_logger.level
    db_logger.setLevel(logging.ERROR)
    db_logger.addHandler(stream_handler)
    caplog.set_level(logging.ERROR, logger="api.database")

    try:
        with patch("api.database.DATABASE_URL", synthetic_url), \
             patch("api.database._IS_POSTGRES", True), \
             patch("api.database.engine") as mock_engine:
            # Simulate connection/engine failure containing exception with synthetic password
            mock_conn = AsyncMock()
            mock_conn.run_sync.side_effect = Exception(
                f"connection failed for postgresql+asyncpg://postgres.test_project:{synthetic_pass}@db.test_project.supabase.co:5432/postgres password={synthetic_pass}"
            )
            mock_engine.connect.return_value.__aenter__.return_value = mock_conn

            with pytest.raises(Exception):
                await init_db()

        captured_logs = log_stream.getvalue() + "\n" + caplog.text
        # Strict assertions: synthetic password and credential tokens MUST NEVER appear in captured logs
        assert synthetic_pass not in captured_logs, "Synthetic database password leaked in init_db error log!"
        assert f":{synthetic_pass}@" not in captured_logs
        assert f"password={synthetic_pass}" not in captured_logs
        assert "[REDACTED]" in captured_logs
    finally:
        db_logger.removeHandler(stream_handler)
        db_logger.setLevel(original_level)
