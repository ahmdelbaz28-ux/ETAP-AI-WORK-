"""tests/test_feature_flag_seed_reconciliation.py — Seed-row reconciliation contract.

Commit chain 0193a0157 + seed reconciliation: `seed_feature_flags_if_needed`
must bring UNTOUCHED seed rows (updated_by == "system_seed") back in line with
owner-approved code defaults, while rows modified by any admin identity are
preserved verbatim. This keeps the admin UI, the public agents catalog and the
execution gate from drifting apart after code-level GA promotions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.database import Base
from api.feature_flags import (
    DEFAULT_FEATURE_FLAGS,
    FeatureFlagRecord,
    seed_feature_flags_if_needed,
)


@pytest.mark.asyncio
async def test_seed_reconciles_untouched_rows_and_preserves_admin_rows(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'flags_recon.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[FeatureFlagRecord.__table__])
    Session = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.now(timezone.utc)
    stale_seed_row = FeatureFlagRecord(
        key="arc_flash",
        enabled=False,
        status="pilot",
        description="stale seeded row",
        rollout_percentage=0,
        updated_at=now - timedelta(days=30),
        updated_by="system_seed",
    )
    admin_row = FeatureFlagRecord(
        key="battery_storage",
        enabled=False,
        status="beta",
        description="admin decision",
        rollout_percentage=0,
        updated_at=now - timedelta(days=1),
        updated_by="admin-owner",
    )
    matched_seed_row = FeatureFlagRecord(
        key="data_import",
        enabled=True,
        status="beta",
        description=DEFAULT_FEATURE_FLAGS["data_import"]["description"],
        rollout_percentage=100,
        updated_at=now - timedelta(hours=2),
        updated_by="system_seed",
    )
    async with Session() as session:
        session.add_all([stale_seed_row, admin_row, matched_seed_row])
        await session.commit()

        with patch("api.feature_flags._is_dev_test_env", return_value=True):
            await seed_feature_flags_if_needed(session)

        rows = {
            r.key: r
            for r in (await session.execute(select(FeatureFlagRecord))).scalars().all()
        }

    # 1. Untouched stale seed row reconciled to the owner-approved GA default.
    arc = rows["arc_flash"]
    assert arc.enabled is True
    assert arc.status == "ga"
    assert arc.rollout_percentage == 100
    assert arc.updated_by == "system_seed"  # remains a seed-managed row

    # 2. Admin-touched row preserved verbatim (authoritative admin decision).
    battery = rows["battery_storage"]
    assert battery.enabled is False
    assert battery.status == "beta"
    assert battery.updated_by == "admin-owner"

    # 3. Already-matching seed row left untouched (no churn).
    data_import = rows["data_import"]
    assert data_import.enabled is True
    assert data_import.status == "beta"
    assert data_import.rollout_percentage == 100

    # 4. Missing default keys were seeded.
    for key in DEFAULT_FEATURE_FLAGS:
        assert key in rows

    await engine.dispose()
