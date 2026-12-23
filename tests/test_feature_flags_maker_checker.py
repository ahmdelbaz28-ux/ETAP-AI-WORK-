"""tests/test_feature_flags_maker_checker.py — Verify Maker-Checker enforcement and concurrency locking on feature flags."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

import api.feature_flags as ff
from api.dependencies import CurrentUser, get_api_key, get_current_user_from_header


@pytest.fixture
def ff_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "flags.json"
    db_file.write_text(json.dumps(ff.DEFAULT_FEATURE_FLAGS), encoding="utf-8")
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db_file))
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "secret-admin-key")
    ff._async_flag_lock = None

    # Isolation guard: PUT endpoints mutate the module-global runtime snapshot.
    # Snapshot-and-restore it so leaks cannot flip later tests in the same
    # process (e.g. agents-catalog honesty assertions).
    prev_snapshot = {k: dict(v) for k, v in ff._RUNTIME_FLAGS_SNAPSHOT.items()}
    prev_init = ff._FLAGS_INITIALIZED_FROM_DB

    app = FastAPI()
    app.include_router(ff.router)

    # DB isolation guard: the router's get_db dependency resolves the GLOBAL
    # app engine (which may be a persistent file DB when DATABASE_URL leaks
    # into the environment). Bind this test app to a throwaway SQLite engine
    # so toggles can never durably mutate shared state in any environment.
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from api.database import get_db

    test_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'flags_router.db'}")
    TestSession = async_sessionmaker(test_engine, expire_on_commit=False)

    async def _override_get_db():
        async with TestSession() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db

    yield app, db_file

    app.dependency_overrides.pop(get_db, None)
    ff._async_flag_lock = None
    ff._FLAGS_INITIALIZED_FROM_DB = prev_init
    ff._RUNTIME_FLAGS_SNAPSHOT.clear()
    ff._RUNTIME_FLAGS_SNAPSHOT.update(prev_snapshot)
    test_engine.sync_engine.dispose()


def test_put_feature_flag_maker_checker_enforcement(ff_app):
    app, db_file = ff_app
    client = TestClient(app)

    # 1. Non-admin user (role="engineer") -> 403 MAKER_CHECKER_VIOLATION
    app.dependency_overrides[get_api_key] = lambda: "secret-admin-key"
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id="eng-1",
        username="engineer",
        email="eng@example.com",
        role="engineer",
    )

    res = client.put(
        "/api/v1/feature-flags/harmonic_analysis",
        json={"enabled": True},
        headers={"X-API-Key": "secret-admin-key", "Authorization": "Bearer fake-token"},
    )
    assert res.status_code == 403
    assert "MAKER_CHECKER_VIOLATION" in res.json()["detail"]

    # 2. Admin user (role="admin") -> 200 OK
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id="admin-1",
        username="admin",
        email="admin@example.com",
        role="admin",
    )

    res = client.put(
        "/api/v1/feature-flags/harmonic_analysis",
        json={"enabled": True},
        headers={"X-API-Key": "secret-admin-key", "Authorization": "Bearer fake-token"},
    )
    assert res.status_code == 200
    assert res.json()["enabled"] is True

    # 3. GET read remains accessible with API key alone
    res_get = client.get(
        "/api/v1/feature-flags/harmonic_analysis", headers={"X-API-Key": "secret-admin-key"}
    )
    assert res_get.status_code == 200
    assert res_get.json()["enabled"] is True


@pytest.mark.asyncio
async def test_concurrent_put_feature_flags(ff_app):
    """Verify async lock safety and atomic updates under concurrent load."""
    app, db_file = ff_app

    app.dependency_overrides[get_api_key] = lambda: "secret-admin-key"
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id="admin-1",
        username="admin",
        email="admin@example.com",
        role="admin",
    )

    flags_to_toggle = [
        "harmonic_analysis",
        "motor_starting",
        "transient_stability",
        "optimal_power_flow",
    ]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def toggle_flag(flag_name: str, enable: bool):
            return await client.put(
                f"/api/v1/feature-flags/{flag_name}",
                json={"enabled": enable},
                headers={"X-API-Key": "secret-admin-key", "Authorization": "Bearer admin-token"},
            )

        tasks = [
            toggle_flag(flags_to_toggle[i % len(flags_to_toggle)], i % 2 == 0)
            for i in range(20)
        ]
        responses = await asyncio.gather(*tasks)

    # Every concurrent PUT must return 200 with no race condition or corruption
    for r in responses:
        assert r.status_code == 200

    # Ensure JSON file remains valid and uncorrupted
    data = json.loads(db_file.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    for k in flags_to_toggle:
        assert k in data
