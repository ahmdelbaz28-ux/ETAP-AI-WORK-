"""tests/cad_bim/test_pairing_manager_redis.py — P0-1 ApprovalStore & Redis Atomicity Tests.

Covers:
1. ApprovalStore Protocol conformance for InMemoryApprovalStore & RedisApprovalStore.
2. InMemoryApprovalStore atomic_create (NX), atomic_consume (consume-once), get, TTL expiry, and delete_expired.
3. RedisApprovalStore atomic Lua scripts (SET NX EX + GET+DEL) against fake client AND real Redis when available.
4. Parallel concurrent race testing guaranteeing zero duplicate consumptions and zero lost approvals.
5. Environment configuration via REDIS_URL and PairingManager dependency injection.
6. API integration with /api/v1/etap/draw/from-project and /api/v1/etap/draw/{id}/resolve using ApprovalStore.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from api.database import Base, get_db
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
    get_optional_current_user_from_header,
)
from api.etap_draw import router as etap_draw_router
from api.projects import router as projects_router
from cad_bim.transport import (
    ApprovalStore,
    InMemoryApprovalStore,
    PairingManager,
    RedisApprovalStore,
    get_approval_store,
)


def _redis_reachable(host: str = "127.0.0.1", port: int = 6379) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


class _FakeLuaRedis:
    """In-process Redis stub executing exact Lua create (SET NX EX) and consume (GET + DEL) semantics."""

    def __init__(self) -> None:
        self._kv: dict[str, tuple[str, int]] = {}
        self.eval_calls: list[str] = []

    async def eval(self, script: str, numkeys: int, *keys_and_args: str):
        assert numkeys == 1
        key = keys_and_args[0]
        self.eval_calls.append(script.strip().splitlines()[0])
        if "SET" in script and '"NX"' in script:
            payload, ttl_s = keys_and_args[1], int(keys_and_args[2])
            if ttl_s <= 0 or key in self._kv:
                return 0
            self._kv[key] = (payload, ttl_s)
            return 1
        if "GET" in script and "DEL" in script:
            entry = self._kv.pop(key, None)
            return entry[0] if entry is not None else None
        raise NotImplementedError("Unexpected Lua script")

    async def get(self, key: str):
        entry = self._kv.get(key)
        return entry[0] if entry is not None else None

    async def scan_iter(self, match: str = "*", count: int = 200):
        prefix = match.rstrip("*")
        for k in list(self._kv.keys()):
            if k.startswith(prefix):
                yield k

    async def ttl(self, key: str) -> int:
        entry = self._kv.get(key)
        return entry[1] if entry is not None else -2

    async def delete(self, key: str) -> int:
        return 1 if self._kv.pop(key, None) is not None else 0


@pytest.mark.asyncio
async def test_protocol_and_inmemory_atomic_lifecycle():
    store = InMemoryApprovalStore()
    assert isinstance(store, ApprovalStore)

    assert await store.atomic_create("act_1", {"project_id": "P1"}, ttl_sec=60) is True
    # Duplicate NX create must fail
    assert await store.atomic_create("act_1", {"project_id": "P1"}, ttl_sec=60) is False

    peeked = await store.get("act_1")
    assert peeked == {"project_id": "P1"}

    consumed = await store.atomic_consume("act_1", consumer_id="checker_1")
    assert consumed is not None
    assert consumed["project_id"] == "P1"
    assert consumed["consumed_by"] == "checker_1"
    assert "consumed_at" in consumed

    # Replay consume must fail atomically
    assert await store.atomic_consume("act_1", consumer_id="checker_2") is None
    assert await store.get("act_1") is None


@pytest.mark.asyncio
async def test_inmemory_delete_expired():
    store = InMemoryApprovalStore()
    assert await store.atomic_create("act_fast", {"ok": 1}, ttl_sec=1) is True
    # Simulate immediate expiry by setting internal monotonic deadline in the past
    payload, _ = store._records["act_fast"]
    store._records["act_fast"] = (payload, 0.0)
    assert await store.get("act_fast") is None

    assert await store.atomic_create("act_fast2", {"ok": 2}, ttl_sec=1) is True
    payload2, _ = store._records["act_fast2"]
    store._records["act_fast2"] = (payload2, 0.0)
    assert await store.delete_expired() == 1


@pytest.mark.asyncio
async def test_redis_store_lua_scripts_with_fake_client():
    fake = _FakeLuaRedis()
    store = RedisApprovalStore(client=fake, key_prefix="test:apr:")
    assert isinstance(store, ApprovalStore)

    created = await store.atomic_create("act_lua", {"tenant": "t1", "action": "draw"}, ttl_sec=300)
    assert created is True
    # Duplicate SET NX must return False
    assert await store.atomic_create("act_lua", {"tenant": "t1", "action": "draw"}, ttl_sec=300) is False

    got = await store.get("act_lua")
    assert got == {"tenant": "t1", "action": "draw"}

    # Concurrent race of 10 coroutines trying to consume the exact same key
    results = await asyncio.gather(*[store.atomic_consume("act_lua", f"worker_{i}") for i in range(10)])
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert winners[0]["tenant"] == "t1"
    assert len(fake.eval_calls) >= 12


@pytest.mark.asyncio
async def test_get_approval_store_env_and_di(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    mem_store = get_approval_store()
    assert isinstance(mem_store, InMemoryApprovalStore)

    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    red_store = get_approval_store()
    assert isinstance(red_store, RedisApprovalStore)
    assert red_store.redis_url == "redis://127.0.0.1:6379/0"

    custom_store = InMemoryApprovalStore()
    pm = PairingManager(approval_store=custom_store)
    assert pm.approval_store is custom_store


@pytest.mark.asyncio
async def test_live_redis_concurrency_when_available():
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if not _redis_reachable("127.0.0.1", 6379):
        pytest.skip("Local Redis 6379 not running; live Redis check skipped")

    prefix = f"test:concurrent:{uuid.uuid4().hex[:8]}:"
    store_a = RedisApprovalStore(redis_url=redis_url, key_prefix=prefix)
    store_b = RedisApprovalStore(redis_url=redis_url, key_prefix=prefix)
    try:
        total = 60
        for idx in range(total):
            ok = await store_a.atomic_create(f"id_{idx}", {"idx": idx}, ttl_sec=60)
            assert ok is True

        # Workers from two independent store clients race on every key
        tasks = []
        for idx in range(total):
            tasks.append(store_a.atomic_consume(f"id_{idx}", "worker_A"))
            tasks.append(store_b.atomic_consume(f"id_{idx}", "worker_B"))
            tasks.append(store_a.atomic_consume(f"id_{idx}", "worker_C"))

        results = await asyncio.gather(*tasks)
        winners = [r for r in results if r is not None]
        winner_ids = {r["idx"] for r in winners}
        assert len(winners) == total
        assert len(winner_ids) == total
    finally:
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_etap_draw_api_creates_and_consumes_in_approval_store(tmp_path, monkeypatch: pytest.MonkeyPatch):
    import api.etap_draw as draw_mod
    import api.feature_flags as ff
    from etap_integration.etap_rest import DrawResult
    from etap_integration.post_draw_verifier import BusVerificationDetail, NetworkVerificationResult

    flags_file = tmp_path / "flags.json"
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(flags_file))
    monkeypatch.setenv("ETAP_REST_ALLOWLIST", "tenant_redis_api")
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
    flags_file.write_text(
        json.dumps(
            {
                "etap_rest_draw": {"enabled": True, "status": "ga", "rollout_percentage": 100},
                "etap_draw_full_network": {"enabled": True, "status": "ga", "rollout_percentage": 100},
                "zenon_import": {"enabled": True, "status": "ga", "rollout_percentage": 100},
            }
        ),
        encoding="utf-8",
    )

    shared_store = InMemoryApprovalStore()
    monkeypatch.setattr(draw_mod, "_get_configured_approval_store", lambda: shared_store)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        app = FastAPI()
        app.include_router(projects_router)
        app.include_router(etap_draw_router)

        active = {
            "user": CurrentUser(
                user_id="maker_u",
                username="maker_u",
                email="maker@etap.local",
                role="engineer",
                tenant_id="tenant_redis_api",
            )
        }

        async def _override_db():
            yield db

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_api_key] = lambda: "k"
        app.dependency_overrides[get_current_user_from_header] = lambda: active["user"]
        app.dependency_overrides[get_optional_current_user_from_header] = lambda: active["user"]

        mock_rest = AsyncMock()
        mock_rest.apply_draw = AsyncMock(
            return_value=DrawResult(created_ids=["E1", "E2"], drawing_id="DRW-REDIS-1", readback_verified=True)
        )
        monkeypatch.setattr(draw_mod, "get_rest_client_from_env", lambda: mock_rest)
        monkeypatch.setattr(
            draw_mod,
            "dispatch_load_flow_verification",
            AsyncMock(
                return_value=NetworkVerificationResult(
                    passed=True,
                    status="verified",
                    max_voltage_diff_pct=0.1,
                    bus_comparisons={
                        "B1": BusVerificationDetail(
                            bus_id="B1",
                            expected_v_pu=1.0,
                            calculated_v_pu=1.0,
                            diff_pct=0.0,
                            passed=True,
                            message="OK",
                        )
                    },
                )
            ),
        )

        with TestClient(app) as client:
            proj = client.post(
                "/api/v1/projects",
                json={
                    "name": "REDIS_SUB",
                    "system_config": {
                        "zenon_network": {
                            "contract_version": "1.0.0",
                            "project": {"name": "REDIS_SUB", "source_system": "zenon"},
                            "buses": [
                                {"id": "B1", "name": "132kV", "base_kv": 132.0, "v_mag": 1.0, "v_ang": 0.0, "bus_type": "slack"},
                                {"id": "B2", "name": "33kV", "base_kv": 33.0, "v_mag": 0.99, "v_ang": -1.0, "bus_type": "pq"},
                            ],
                            "transformers": [
                                {
                                    "id": "T1",
                                    "name": "T1",
                                    "from_bus": "B1",
                                    "to_bus": "B2",
                                    "rating_mva": 40.0,
                                    "prim_kv": 132.0,
                                    "sec_kv": 33.0,
                                    "r_pu": 0.005,
                                    "x_pu": 0.1,
                                    "tap_ratio": 1.0,
                                }
                            ],
                            "breakers": [],
                            "lines": [],
                            "loads": [],
                        }
                    },
                },
            )
            assert proj.status_code in (200, 201), proj.text
            pid = (proj.json().get("project") or proj.json().get("data") or proj.json())["id"]

            propose = client.post(
                "/api/v1/etap/draw/from-project",
                json={"project_id": pid, "reason": "Verify Redis approval store create"},
            )
            assert propose.status_code == 202, propose.text
            action_id = propose.json()["action_id"]

            # Approval exists in ApprovalStore immediately after propose
            assert await shared_store.get(action_id) is not None

            # Checker approves -> consumes from ApprovalStore atomically
            active["user"] = CurrentUser(
                user_id="checker_u",
                username="checker_u",
                email="checker@etap.local",
                role="admin",
                tenant_id="tenant_redis_api",
            )
            resolve = client.post(
                f"/api/v1/etap/draw/{action_id}/resolve",
                json={"decision": "approve", "reason": "Approved"},
            )
            assert resolve.status_code == 200, resolve.text
            assert resolve.json()["success"] is True
            assert await shared_store.get(action_id) is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_cross_worker_desktop_approval_via_live_redis(monkeypatch: pytest.MonkeyPatch):
    """Verify Worker A desktop approval can be consumed once by Worker B via Redis and replay fails."""
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if not _redis_reachable("127.0.0.1", 6379):
        pytest.skip("Local Redis 6379 not running; live cross-worker desktop test skipped")

    from fastapi import HTTPException

    from api.cad_bim_routes import (
        _DESKTOP_APPROVALS,
        _release_desktop_approval_async,
        _validate_and_consume_desktop_approval_async,
        create_desktop_approval,
    )

    monkeypatch.setenv("REDIS_URL", redis_url)
    maker = CurrentUser(
        user_id="admin_worker_a",
        username="admin_worker_a",
        email="admin_a@etap.local",
        role="admin",
        tenant_id="t_multi",
    )
    payload = {"path": r"C:\projects\substation.dwg"}
    rec = await create_desktop_approval(
        action="open_document",
        payload=payload,
        ttl_minutes=5,
        current_user=maker,
    )

    # Simulate Worker B with empty local _DESKTOP_APPROVALS dict
    _DESKTOP_APPROVALS.clear()

    consumed_rec = await _validate_and_consume_desktop_approval_async(
        rec.id,
        tenant_id="t_multi",
        action="open_document",
        payload=payload,
        executor_user_id="eng_worker_b",
    )
    assert consumed_rec.id == rec.id

    # Worker C replay fails because key was atomically deleted from Redis
    with pytest.raises(HTTPException) as exc_replay:
        await _validate_and_consume_desktop_approval_async(
            rec.id,
            tenant_id="t_multi",
            action="open_document",
            payload=payload,
            executor_user_id="eng_worker_c",
        )
    assert exc_replay.value.status_code == 403

    # Release restores key for retry, then final cleanup consumes it cleanly
    await _release_desktop_approval_async(consumed_rec)
    retried = await _validate_and_consume_desktop_approval_async(
        rec.id,
        tenant_id="t_multi",
        action="open_document",
        payload=payload,
        executor_user_id="eng_worker_b",
    )
    assert retried.id == rec.id


@pytest.mark.asyncio
async def test_etap_draw_from_project_and_resolve_via_real_redis(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """End-to-end API proof that POST /from-project writes to live Redis and POST /resolve consumes from live Redis."""
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if not _redis_reachable("127.0.0.1", 6379):
        pytest.skip("Local Redis 6379 not running; live API Redis roundtrip skipped")

    import api.etap_draw as draw_mod
    import api.feature_flags as ff
    from etap_integration.etap_rest import DrawResult
    from etap_integration.post_draw_verifier import BusVerificationDetail, NetworkVerificationResult

    flags_file = tmp_path / "flags_live_redis.json"
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(flags_file))
    monkeypatch.setenv("ETAP_REST_ALLOWLIST", "tenant_real_redis")
    monkeypatch.setenv("REDIS_URL", redis_url)
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
    flags_file.write_text(
        json.dumps(
            {
                "etap_rest_draw": {"enabled": True, "status": "ga", "rollout_percentage": 100},
                "etap_draw_full_network": {"enabled": True, "status": "ga", "rollout_percentage": 100},
                "zenon_import": {"enabled": True, "status": "ga", "rollout_percentage": 100},
            }
        ),
        encoding="utf-8",
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        app = FastAPI()
        app.include_router(projects_router)
        app.include_router(etap_draw_router)

        active = {
            "user": CurrentUser(
                user_id="maker_live",
                username="maker_live",
                email="maker@etap.local",
                role="engineer",
                tenant_id="tenant_real_redis",
            )
        }

        async def _override_db():
            yield db

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_api_key] = lambda: "k"
        app.dependency_overrides[get_current_user_from_header] = lambda: active["user"]
        app.dependency_overrides[get_optional_current_user_from_header] = lambda: active["user"]

        mock_rest = AsyncMock()
        mock_rest.apply_draw = AsyncMock(
            return_value=DrawResult(created_ids=["E1"], drawing_id="DRW-LIVE-REDIS", readback_verified=True)
        )
        monkeypatch.setattr(draw_mod, "get_rest_client_from_env", lambda: mock_rest)
        monkeypatch.setattr(
            draw_mod,
            "dispatch_load_flow_verification",
            AsyncMock(
                return_value=NetworkVerificationResult(
                    passed=True,
                    status="verified",
                    max_voltage_diff_pct=0.05,
                    bus_comparisons={
                        "B1": BusVerificationDetail(
                            bus_id="B1",
                            expected_v_pu=1.0,
                            calculated_v_pu=1.0,
                            diff_pct=0.0,
                            passed=True,
                            message="OK",
                        )
                    },
                )
            ),
        )

        with TestClient(app) as client:
            proj = client.post(
                "/api/v1/projects",
                json={
                    "name": "REAL_REDIS_SUB",
                    "system_config": {
                        "zenon_network": {
                            "contract_version": "1.0.0",
                            "project": {"name": "REAL_REDIS_SUB", "source_system": "zenon"},
                            "buses": [
                                {"id": "B1", "name": "132kV", "base_kv": 132.0, "v_mag": 1.0, "v_ang": 0.0, "bus_type": "slack"},
                                {"id": "B2", "name": "33kV", "base_kv": 33.0, "v_mag": 0.99, "v_ang": -1.0, "bus_type": "pq"},
                            ],
                            "transformers": [
                                {
                                    "id": "T1",
                                    "name": "T1",
                                    "from_bus": "B1",
                                    "to_bus": "B2",
                                    "rating_mva": 40.0,
                                    "prim_kv": 132.0,
                                    "sec_kv": 33.0,
                                    "r_pu": 0.005,
                                    "x_pu": 0.1,
                                    "tap_ratio": 1.0,
                                }
                            ],
                            "breakers": [],
                            "lines": [],
                            "loads": [],
                        }
                    },
                },
            )
            assert proj.status_code in (200, 201), proj.text
            pid = (proj.json().get("project") or proj.json().get("data") or proj.json())["id"]

            propose = client.post(
                "/api/v1/etap/draw/from-project",
                json={"project_id": pid, "reason": "Verify real Redis store from API"},
            )
            assert propose.status_code == 202, propose.text
            action_id = propose.json()["action_id"]

            check_store = get_approval_store(redis_url)
            try:
                assert await check_store.get(action_id) is not None

                active["user"] = CurrentUser(
                    user_id="checker_live",
                    username="checker_live",
                    email="checker@etap.local",
                    role="admin",
                    tenant_id="tenant_real_redis",
                )
                resolve = client.post(
                    f"/api/v1/etap/draw/{action_id}/resolve",
                    json={"decision": "approve", "reason": "Approved via real Redis"},
                )
                assert resolve.status_code == 200, resolve.text
                assert resolve.json()["success"] is True
                assert await check_store.get(action_id) is None
            finally:
                await check_store.close()
    await engine.dispose()
