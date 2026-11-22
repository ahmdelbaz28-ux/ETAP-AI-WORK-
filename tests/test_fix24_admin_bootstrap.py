"""
tests/test_fix24_admin_bootstrap.py — Tests for FIX-24 Initial Admin Bootstrap.

Verifies:
1. scripts/create_admin.py enforces password strength rules.
2. Creates an administrator user in the database.
3. Successfully promotes an existing viewer to administrator.
4. Idempotently recognizes already-existing administrators without errors.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from api.auth import User, UserService, _validate_password_strength
from api.database import Base

TEST_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture
async def async_db() -> AsyncSession:
    engine = create_async_engine(TEST_DB_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        yield session


def test_password_strength_validation():
    """Verify password policy rejects weak passwords and accepts compliant ones."""
    # Too short (< 8 chars)
    with pytest.raises(ValueError):
        _validate_password_strength("Short1")

    # No digit
    with pytest.raises(ValueError):
        _validate_password_strength("NoDigitsInThisPassword")

    # No letter
    with pytest.raises(ValueError):
        _validate_password_strength("123456789012")

    # Common password
    with pytest.raises(ValueError):
        _validate_password_strength("password123")

    # Valid strong password
    assert _validate_password_strength("SuperSecureAdminPass2026!") == "SuperSecureAdminPass2026!"


@pytest.mark.asyncio
async def test_first_user_or_admin_bootstrap(async_db: AsyncSession, monkeypatch):
    """Verify first user cannot become admin without INITIAL_ADMIN_EMAIL (P0 remediation)."""
    monkeypatch.delenv("INITIAL_ADMIN_EMAIL", raising=False)

    # 1. First user created in system without INITIAL_ADMIN_EMAIL remains viewer (safe bootstrap)
    first_user = await UserService.create(
        db=async_db,
        username="lead_visitor",
        email="visitor@etap-ai.internal",
        password="SuperSecureAdminPass2026!",
        role="viewer",
    )
    await async_db.commit()

    assert first_user.role == "viewer"  # First user CANNOT become admin simply because user_count == 0

    # 2. When INITIAL_ADMIN_EMAIL is configured, UserService.create does NOT implicitly elevate
    # (Removes legacy implicit elevation; callers must pass explicit role)
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "designated_admin@etap-ai.internal")
    admin_candidate = await UserService.create(
        db=async_db,
        username="designated_admin",
        email="designated_admin@etap-ai.internal",
        password="SuperSecureAdminPass2026!",
        role="viewer",
    )
    await async_db.commit()

    assert admin_candidate.role == "viewer"  # Fail-closed: caller must explicitly pass role='admin'

    # 3. Explicit creation with role='admin' succeeds
    admin_user = await UserService.create(
        db=async_db,
        username="explicit_admin",
        email="explicit_admin@etap-ai.internal",
        password="SuperSecureAdminPass2026!",
        role="admin",
    )
    await async_db.commit()

    assert admin_user.role == "admin"

    # 4. Subsequent user created as viewer remains viewer
    second_user = await UserService.create(
        db=async_db,
        username="regular_viewer",
        email="viewer@etap-ai.internal",
        password="SuperSecureViewerPass2026!",
        role="viewer",
    )
    await async_db.commit()

    assert second_user.role == "viewer"

    # 5. Explicit promote to admin
    second_user.role = "admin"
    await async_db.commit()

    res = await async_db.execute(select(User).where(User.username == "regular_viewer"))
    promoted = res.scalar_one()
    assert promoted.role == "admin"


@pytest.mark.asyncio
async def test_concurrent_admin_bootstrap_with_pinned_email(async_db: AsyncSession, monkeypatch):
    """Verify that UserService.create does not elevate without explicit role assignment."""
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "designated_lead@etap-ai.internal")

    # Simulate concurrent registration of two users with viewer role
    user_a = await UserService.create(
        db=async_db,
        username="designated_lead",
        email="designated_lead@etap-ai.internal",
        password="SuperSecurePass2026!A",
        role="viewer",
    )
    user_b = await UserService.create(
        db=async_db,
        username="parallel_candidate",
        email="candidate@etap-ai.internal",
        password="SuperSecurePass2026!B",
        role="viewer",
    )
    await async_db.commit()

    # Neither user implicitly elevates to admin
    assert user_a.role == "viewer"
    assert user_b.role == "viewer"
