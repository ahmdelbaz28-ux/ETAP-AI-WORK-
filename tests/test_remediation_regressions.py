"""Regression tests for W-03 (Export/Postgres lock/PDF size), W-07 (strict flags), W-16 (durable import preview), and W-18e (Redis/Router/PSO)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.data_import as data_import_mod
import api.feature_flags as feature_flags_mod
import api.redis_client as redis_client_mod
from api.approvals import PendingAction
from api.database import async_session
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
)
from api.export import _get_project_studies
from api.results_store import ResultRecord
from api.services.export_generator import generate_pdf_export
from api.services.study_execution_service import get_next_revision_number
from coordination.coordination import CoordinationEngine

ROOT = Path(__file__).resolve().parent.parent
UTC = timezone.utc


@pytest.mark.asyncio
async def test_get_next_revision_number_locks_project_not_max_on_postgres() -> None:
    """W-03: Postgres branch must lock parent Project row, never FOR UPDATE on aggregate MAX."""
    executed_sql: list[str] = []

    class FakeResult:
        def __init__(self, val: int | None) -> None:
            self._val = val

        def scalar(self) -> int | None:
            return self._val

    class FakePostgresSession:
        def get_bind(self):
            return SimpleNamespace(name="postgresql")

        async def execute(self, stmt):
            sql = str(stmt)
            executed_sql.append(sql)
            return FakeResult(4 if len(executed_sql) == 2 else None)

    next_rev = await get_next_revision_number(FakePostgresSession(), project_id="proj_pg_1")  # type: ignore[arg-type]
    assert next_rev == 4
    assert len(executed_sql) == 2
    assert "FROM projects" in executed_sql[0]
    assert "FOR UPDATE" in executed_sql[0].upper()
    assert "MAX(" not in executed_sql[0].upper()
    assert "STUDY_VERSIONS" in executed_sql[1].upper()
    assert "FOR UPDATE" not in executed_sql[1].upper()


def test_generate_pdf_export_50_bus_uncompressed_size_and_sections() -> None:
    """W-03: 50-bus PDF maps voltage_magnitude/voltage_angle, exceeds 10 KB, and includes Section 2.1 & 4."""
    buses = [
        {
            "id": f"Bus_{i}",
            "name": f"Bus_{i}",
            "voltage_magnitude": 0.99 - i * 0.001,
            "voltage_angle": -i * 0.1,
            "base_kv": 11.0,
        }
        for i in range(50)
    ]
    studies = [
        {
            "study_type": "load_flow",
            "title": "Load Flow Study",
            "status": "completed",
            "summary": {"total_buses": 50, "converged": True},
            "results": {
                "buses": buses,
                "branches": [
                    {
                        "id": "L1",
                        "from_bus": "Bus_0",
                        "to_bus": "Bus_1",
                        "loading_pct": 45.2,
                        "p_mw": 1.2,
                        "q_mvar": 0.4,
                    }
                ],
                "metrics": {"converged": True, "iterations": 4},
            },
        }
    ]
    pdf = generate_pdf_export({"name": "50-Bus Plant", "id": "p_50", "nominal_kv": 11.0}, studies)
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 10_240
    assert b"Bus Voltage Profile" in pdf
    assert b"HAS_VOLT_TABLE" in pdf
    assert b"Engineering Methodology" in pdf


@pytest.mark.asyncio
async def test_get_project_studies_falls_back_to_result_store() -> None:
    """W-03: Export falls back to ResultRecord when StudyResult has no rows for the project."""
    proj_id = f"proj_rs_{uuid.uuid4().hex[:8]}"
    rec_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    async with async_session() as session:
        session.add(
            ResultRecord(
                id=rec_id,
                tenant_id="tenant_w03",
                project_id=proj_id,
                created_by="user_w03",
                summary_json={
                    "study_type": "load_flow",
                    "status": "completed",
                    "data": {
                        "converged": True,
                        "buses": [{"id": "B1", "voltage_magnitude": 1.0, "voltage_angle": 0.0, "base_kv": 11.0}],
                    },
                },
                created_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        await session.commit()

    try:
        async with async_session() as session:
            studies = await _get_project_studies(proj_id, session)
        assert len(studies) == 1
        assert studies[0].study_type == "load_flow"
        assert studies[0].status == "completed"
        assert studies[0].results["converged"] is True
    finally:
        async with async_session() as session:
            rec = await session.get(ResultRecord, rec_id)
            if rec is not None:
                await session.delete(rec)
                await session.commit()


@pytest.mark.asyncio
async def test_durable_import_preview_survives_ram_cache_clear(tmp_path, monkeypatch) -> None:
    """W-16: Clearing _pending_previews does not break execute_import because preview persists in ResultRecord."""
    monkeypatch.setenv("RESULT_STORE_DIR", str(tmp_path / "results"))
    maker = CurrentUser(
        user_id="maker_w16",
        username="maker_w16",
        email="maker_w16@ahmedetap.com",
        role="engineer",
        tenant_id="tenant_w16",
    )
    holder = {"user": maker}
    test_app = FastAPI()
    test_app.include_router(data_import_mod.router)
    test_app.dependency_overrides[get_current_user_from_header] = lambda: holder["user"]
    test_app.dependency_overrides[get_api_key] = lambda: holder["user"]

    client = TestClient(test_app)
    model = {"buses": [{"id": "B1", "voltage_kv": 13.8}]}
    prev_res = client.post(
        "/api/v1/import/preview",
        files={"file": ("net.json", json.dumps(model).encode("utf-8"), "application/json")},
    )
    assert prev_res.status_code == 200, prev_res.text
    preview_id = prev_res.json()["preview_id"]

    # Simulate worker switch / restart clearing RAM cache
    with data_import_mod._previews_lock:
        data_import_mod._pending_previews.clear()

    action_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    async with async_session() as session:
        session.add(
            PendingAction(
                id=action_id,
                tenant_id="tenant_w16",
                session_id="sess_w16",
                tool="data_import",
                args_hash="hash_w16",
                risk_class="critical",
                status="approved",
                expires_at=now + timedelta(minutes=10),
                created_at=now,
                requested_by_user_id="maker_w16",
                requested_by_role="engineer",
                decided_by_user_id="checker_w16",
                decided_by_role="senior_engineer",
                args={"preview_id": preview_id},
            )
        )
        await session.commit()

    exec_res = client.post(
        "/api/v1/import/execute",
        json={"preview_id": preview_id, "approval_id": action_id, "project_name": "proj_w16"},
        headers={"Idempotency-Key": f"idem_w16_{uuid.uuid4().hex[:8]}"},
    )
    assert exec_res.status_code == 200, exec_res.text
    assert exec_res.json()["success"] is True


def test_etap_draw_and_live_values_use_strict_flags_no_load_flags_bypass() -> None:
    """W-07: api/etap_draw.py and live_values.py must not bypass via _load_flags and must toggle live."""
    draw_src = (ROOT / "api" / "etap_draw.py").read_text(encoding="utf-8")
    live_src = (ROOT / "integrations" / "zenon_network_export" / "live_values.py").read_text(
        encoding="utf-8"
    )
    assert "_load_flags" not in draw_src
    assert "_load_flags" not in live_src
    assert "is_strict_feature_enabled" in draw_src
    assert "is_strict_feature_enabled" in live_src


@pytest.mark.asyncio
async def test_redis_mark_unavailable_fast_fail_cooldown() -> None:
    """W-18e: mark_redis_unavailable triggers fast-fail None return in <50ms."""
    prev_until = redis_client_mod._redis_unavailable_until
    try:
        redis_client_mod.mark_redis_unavailable(cooldown_sec=5.0)
        t0 = time.perf_counter()
        client = await redis_client_mod.get_redis()
        elapsed = time.perf_counter() - t0
        assert client is None
        assert elapsed < 0.05
    finally:
        redis_client_mod._redis_unavailable_until = prev_until


def test_bandit_router_and_pso_coordination_respect_feature_flags(monkeypatch) -> None:
    """W-18e: use_pso_coordination and use_bandit_router stay fail-closed unless strictly enabled."""
    from agents.optimizers.bandit_router import ContextualBanditRouter
    from agents.orchestrator import ChiefEngineeringOrchestrator
    from agents.router import GoalRouter

    monkeypatch.delenv("FEATURE_FLAG_USE_PSO_COORDINATION", raising=False)
    monkeypatch.delenv("FEATURE_FLAG_USE_BANDIT_ROUTER", raising=False)

    ce_off = CoordinationEngine()
    assert ce_off._pso_impl is None

    monkeypatch.setenv("FEATURE_FLAG_USE_PSO_COORDINATION", "true")
    ce_on = CoordinationEngine()
    assert ce_on._pso_impl is not None

    orch_off = ChiefEngineeringOrchestrator(enable_bandit_router=None)
    assert isinstance(orch_off.router, GoalRouter)

    monkeypatch.setenv("FEATURE_FLAG_USE_BANDIT_ROUTER", "true")
    orch_on = ChiefEngineeringOrchestrator(enable_bandit_router=None)
    assert isinstance(orch_on.router, ContextualBanditRouter)


def test_abac_resolve_action_maps_import_providers_and_aux_health() -> None:
    """W-16 / Staging telemetry: /api/v1/import/*, providers/catalog, etap-gui/health, gis/status must not fall into unmapped."""
    from security.abac import resolve_action

    assert resolve_action("GET", "/api/v1/import/formats") == "read"
    assert resolve_action("POST", "/api/v1/import/preview") == "execute"
    assert resolve_action("POST", "/api/v1/import/execute") == "execute"
    assert resolve_action("POST", "/api/v1/import/upload") == "execute"
    assert resolve_action("GET", "/api/v1/providers/catalog") == "read"
    assert resolve_action("GET", "/api/v1/etap-gui/health") == "read"
    assert resolve_action("GET", "/api/v1/gis/status") == "read"
    # Fail-closed guard: unmapped write/unknown paths remain unmapped
    assert resolve_action("POST", "/api/v1/providers/catalog") == "unmapped"
    assert resolve_action("POST", "/api/v1/gis/status") == "unmapped"
    assert resolve_action("GET", "/api/v1/definitely-unknown-route") == "unmapped"


def test_abac_middleware_import_preview_returns_feature_flag_403_not_unmapped(monkeypatch) -> None:
    """Phase A / W-16: POST /api/v1/import/preview through ABACMiddleware returns feature-flag 403, not UNMAPPED."""
    import jwt

    from security.abac import ABACMiddleware

    secret = "test-phase-a-remediation-jwt-secret-32c"
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("JWT_SECRET_KEY", secret)
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
    monkeypatch.setattr(data_import_mod, "is_feature_enabled", lambda name, default=False: False)

    engineer = CurrentUser(
        user_id="eng_phase_a",
        username="eng_phase_a",
        email="eng_phase_a@ahmedetap.com",
        role="engineer",
        tenant_id="tenant_phase_a",
    )
    app = FastAPI()
    app.include_router(data_import_mod.router)
    app.dependency_overrides[get_current_user_from_header] = lambda: engineer
    app.add_middleware(ABACMiddleware)

    token = jwt.encode(
        {
            "user_id": engineer.user_id,
            "role": engineer.role,
            "tenant_id": engineer.tenant_id,
            "department": "power_systems",
            "region": "MENA",
            "clearance_level": 3,
        },
        secret,
        algorithm="HS256",
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/import/preview",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("net.json", b'{"buses": []}', "application/json")},
    )
    assert resp.status_code == 403, resp.text
    assert "UNMAPPED_ROUTE_ACCESS_DENIED" not in resp.text
    assert "disabled" in str(resp.json().get("detail", "")).lower()

