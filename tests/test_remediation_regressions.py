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
    """W-03 + Semantic pypdf: 50-bus PDF yields semantic bus voltages and sections via pypdf."""
    import io

    from pypdf import PdfReader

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
    reader = PdfReader(io.BytesIO(pdf))
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "Bus Voltage Profile" in extracted
    assert "HAS_VOLT_TABLE" in extracted
    assert "Engineering Methodology" in extracted
    assert "Bus_0" in extracted
    assert "Bus_49" in extracted


@pytest.mark.asyncio
async def test_get_project_studies_falls_back_to_result_store() -> None:
    """W-03: Export falls back to ResultRecord only within strict tenant boundary."""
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
            studies = await _get_project_studies(proj_id, session, tenant_id="tenant_w03")
            cross_tenant = await _get_project_studies(proj_id, session, tenant_id="tenant_other")
        assert len(studies) == 1
        assert studies[0].study_type == "load_flow"
        assert studies[0].status == "completed"
        assert studies[0].results["converged"] is True
        assert cross_tenant == []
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


def test_130_bus_multi_study_pdf_and_excel_semantic_pypdf() -> None:
    """130-bus + multi-study PDF & Excel aggregate all studies and verify semantically via pypdf."""
    import io

    import openpyxl
    from pypdf import PdfReader

    from api.pe_stamp import PEStamp
    from api.services.export_generator import generate_excel_export

    buses_part1 = [
        {
            "name": f"BUS-{i:03d}",
            "voltage_magnitude": 1.00 - (0.06 if i == 130 else (i % 7) * 0.004),
            "voltage_angle": -0.05 * i,
            "base_kv": 13.8,
        }
        for i in range(1, 66)
    ]
    buses_part2 = [
        {
            "name": f"BUS-{i:03d}",
            "voltage_magnitude": 0.99 if i != 130 else 0.935,
            "voltage_angle": -0.05 * i,
            "base_kv": 13.8,
        }
        for i in range(66, 131)
    ]
    studies = [
        {
            "study_type": "load_flow",
            "status": "completed",
            "created_at": datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
            "results": {"converged": True, "buses": buses_part1},
        },
        {
            "study_type": "load_flow",
            "status": "completed",
            "created_at": datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
            "results": {"converged": True, "buses": buses_part2},
        },
        {
            "study_type": "short_circuit",
            "status": "completed",
            "created_at": datetime(2026, 12, 1, 10, 10, tzinfo=UTC),
            "results": {
                "fault_currents": [
                    {"bus": "BUS-001", "ik_ss": 26.4, "ip": 67.3, "sk": 631.0},
                    {"bus": "BUS-130", "ik_ss": 14.8, "ip": 36.1, "sk": 353.8},
                ]
            },
        },
        {
            "study_type": "arc_flash",
            "status": "completed",
            "created_at": datetime(2026, 12, 1, 10, 15, tzinfo=UTC),
            "results": {
                "incident_energy_cal_per_cm2": 7.25,
                "arc_flash_boundary_mm": 1340.0,
                "equipment": "MV-SWGR-130",
            },
        },
    ]

    # Review item 2: the simplified arc flash study is excluded from the certified payload and
    # its seal; the other studies are exported and the block is stated explicitly.
    certifiable = [s["results"] for s in studies if s["study_type"] != "arc_flash"]
    expected_stamp = PEStamp.sign_study(study_data=certifiable)

    pdf_bytes = generate_pdf_export("130-Bus Multi-Study Grid", studies)
    reader = PdfReader(io.BytesIO(pdf_bytes))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    compact_text = text.replace("\n", "")

    import re

    assert "Bus Voltage Profile" in text
    assert "BUS-001" in text
    assert "BUS-130" in text
    assert "0.9350" in text
    assert "PASS" in text
    assert "VIOLATION" in text
    assert expected_stamp.raw_hash in compact_text
    hex_hashes = re.findall(r"[0-9a-f]{64}", compact_text)
    assert len(hex_hashes) >= 2
    assert "26.40" in text
    assert "14.80" in text
    assert "MV-SWGR-130" not in text
    assert "7.25" not in text and "1340" not in text
    assert "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in text

    xlsx_bytes = generate_excel_export("130-Bus Multi-Study Grid", studies)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    assert "Load Flow (IEEE 3002.2)" in wb.sheetnames
    assert "Short Circuit (IEC 60909)" in wb.sheetnames
    assert "Arc Flash (IEEE 1584)" not in wb.sheetnames  # quarantined: no arc flash sheet
    assert any("ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in str(c.value) for row in wb["PE Stamp & Summary"].iter_rows() for c in row)
    lf_names = [row[0] for row in wb["Load Flow (IEEE 3002.2)"].iter_rows(min_row=2, values_only=True)]
    assert "BUS-001" in lf_names
    assert "BUS-130" in lf_names
    assert len(lf_names) == 130


def test_pdf_export_error_raises_instead_of_minimal_fallback(monkeypatch) -> None:
    """Export errors must raise ExportGenerationError, never return a silent 1-page placeholder."""
    import reportlab.platypus

    from api.services.export_generator import ExportGenerationError

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated reportlab layout failure")

    monkeypatch.setattr(reportlab.platypus.SimpleDocTemplate, "build", _boom)

    with pytest.raises(ExportGenerationError, match="PDF export generation failed"):
        generate_pdf_export(
            "Broken Layout",
            [{"study_type": "load_flow", "status": "completed", "results": {"converged": True}}],
        )


@pytest.mark.asyncio
async def test_studies_run_parity_and_cross_tenant_404_both_runtimes(tmp_path, monkeypatch) -> None:
    """Both api/studies.py and hf-space/app.py write SQL StudyResult cleanly with zero false warnings."""
    import importlib.util
    import sys

    from api.auth import _create_access_token
    from api.csrf import generate_csrf_token
    from api.database import init_db
    from api.projects import Project, StudyResult
    from api.routes import app as main_app

    monkeypatch.setenv("RESULT_STORE_DIR", str(tmp_path / "results_parity"))
    monkeypatch.setenv("FEATURE_FLAG_DATA_EXPORT", "true")
    import api.export as export_mod

    monkeypatch.setattr(export_mod, "is_feature_enabled", lambda key, *args, **kwargs: True)

    await init_db()

    # Load hf-space/app.py module
    mod_name = "hf_space_parity_check_app"
    hf_mod = sys.modules.get(mod_name)
    if hf_mod is None:
        spec = importlib.util.spec_from_file_location(mod_name, str(ROOT / "hf-space" / "app.py"))
        assert spec is not None and spec.loader is not None
        hf_mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = hf_mod
        spec.loader.exec_module(hf_mod)

    owner = CurrentUser(
        user_id="parity-owner-1",
        username="parity_owner",
        email="owner@parity.internal",
        role="admin",
        tenant_id="tenant-parity-a",
    )
    intruder = CurrentUser(
        user_id="parity-intruder-2",
        username="parity_intruder",
        email="intruder@parity.internal",
        role="admin",
        tenant_id="tenant-parity-b",
    )

    proj_id = f"proj_parity_{uuid.uuid4().hex[:8]}"
    sys_dict = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "voltage_magnitude": 1.04, "voltage_angle": 0.0, "base_kv": 13.8, "bus_type": "slack"},
            {"bus_id": 2, "voltage_magnitude": 1.0, "voltage_angle": 0.0, "base_kv": 13.8, "bus_type": "pq"},
        ],
        "lines": [{"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.01, "x1": 0.05, "bshunt1": 0.0}],
        "transformers": [],
        "generators": [],
        "loads": [{"load_id": 1, "bus_id": 2, "active_power": 15.0, "reactive_power": 5.0}],
    }
    async with async_session() as db:
        db.add(
            Project(
                id=proj_id,
                tenant_id="tenant-parity-a",
                name="Parity Substation",
                system_config=sys_dict,
                created_by="parity-owner-1",
            )
        )
        await db.commit()

    from httpx import ASGITransport, AsyncClient

    from api.dependencies import (
        get_current_user_from_header,
        get_optional_current_user_from_header,
    )
    from api.rbac import require_permission

    holder = {"user": owner}
    csrf = generate_csrf_token()
    base_headers = {"X-CSRF-Token": csrf, "Origin": "http://testserver"}
    tok = _create_access_token("parity-owner-1", role="admin", tenant_id="tenant-parity-a")
    base_headers["Authorization"] = f"Bearer {tok}"

    for runtime_app in (main_app, hf_mod.app):
        runtime_app.dependency_overrides[get_api_key] = lambda: "test-key"
        runtime_app.dependency_overrides[get_current_user_from_header] = lambda: holder["user"]
        runtime_app.dependency_overrides[get_optional_current_user_from_header] = lambda: holder["user"]
        runtime_app.dependency_overrides[require_permission("export", "create")] = lambda: holder["user"]
        runtime_app.dependency_overrides[require_permission("projects", "read")] = lambda: holder["user"]
        try:
            async with AsyncClient(
                transport=ASGITransport(app=runtime_app), base_url="http://testserver"
            ) as client:
                holder["user"] = owner
                r_run = await client.post(
                    "/api/v1/studies/run",
                    json={"study_type": "load_flow", "project_id": proj_id, "system": sys_dict, "parameters": {}},
                    headers=base_headers,
                )
                assert r_run.status_code == 200, r_run.text
                body = r_run.json()
                assert body["success"] is True
                res_id = body.get("resultId") or body.get("result_id")
                assert res_id
                assert not any("PERSISTENCE_WARNING" in str(w) for w in body.get("warnings", []))

                # GET /api/v1/projects/{id}/studies returns SQL StudyResult linked via result_id
                r_list = await client.get(f"/api/v1/projects/{proj_id}/studies", headers=base_headers)
                assert r_list.status_code == 200, r_list.text
                studies_listed = r_list.json()["studies"]
                assert any(s.get("result_id") == res_id and s.get("status") == "completed" for s in studies_listed)

                # Export PDF / XLSX / CSV / JSON succeed from persisted StudyResult
                for fmt in ("pdf", "xlsx", "csv", "json"):
                    r_exp = await client.post(f"/api/v1/export/{proj_id}/{fmt}", headers=base_headers)
                    assert r_exp.status_code == 200, f"{fmt} failed: {r_exp.text}"

                # Cross-tenant intruder gets 404 on /studies/run, /studies/re-run, /export
                holder["user"] = intruder
                r_x_run = await client.post(
                    "/api/v1/studies/run",
                    json={"study_type": "load_flow", "project_id": proj_id, "system": sys_dict, "parameters": {}},
                    headers=base_headers,
                )
                assert r_x_run.status_code == 404

                r_x_rerun = await client.post(
                    "/api/v1/studies/re-run",
                    json={"project_id": proj_id, "tool": "load_flow", "parameters": {}},
                    headers=base_headers,
                )
                assert r_x_rerun.status_code == 404

                r_x_exp = await client.post(f"/api/v1/export/{proj_id}/pdf", headers=base_headers)
                assert r_x_exp.status_code == 404
        finally:
            runtime_app.dependency_overrides.clear()

    async with async_session() as db:
        from sqlalchemy import delete

        await db.execute(delete(StudyResult).where(StudyResult.project_id == proj_id))
        await db.execute(delete(Project).where(Project.id == proj_id))
        await db.commit()


@pytest.mark.asyncio
async def test_export_empty_and_incomplete_project_fail_closed_409_no_study_results(monkeypatch) -> None:
    """Empty or pending/failed-only projects fail closed with HTTP 409 NO_STUDY_RESULTS."""
    from httpx import ASGITransport, AsyncClient

    import api.export as export_mod
    from api.csrf import generate_csrf_token
    from api.database import init_db
    from api.dependencies import get_current_user_from_header
    from api.projects import Project, StudyResult, StudyStatus
    from api.rbac import require_permission
    from api.routes import app

    monkeypatch.setattr(export_mod, "is_feature_enabled", lambda key, *args, **kwargs: True)
    await init_db()

    user = CurrentUser(
        user_id="empty-owner-1",
        username="empty_owner",
        email="empty@etap.internal",
        role="admin",
        tenant_id="tenant-empty",
    )
    proj_empty = f"proj_empty_{uuid.uuid4().hex[:8]}"
    proj_pending = f"proj_pend_{uuid.uuid4().hex[:8]}"

    async with async_session() as db:
        db.add_all(
            [
                Project(id=proj_empty, tenant_id="tenant-empty", name="Empty Net", created_by="empty-owner-1"),
                Project(id=proj_pending, tenant_id="tenant-empty", name="Pending Net", created_by="empty-owner-1"),
                StudyResult(
                    id=str(uuid.uuid4()),
                    tenant_id="tenant-empty",
                    project_id=proj_pending,
                    study_type="load_flow",
                    status=StudyStatus.PENDING.value,
                    created_by="empty-owner-1",
                ),
                StudyResult(
                    id=str(uuid.uuid4()),
                    tenant_id="tenant-empty",
                    project_id=proj_pending,
                    study_type="short_circuit",
                    status=StudyStatus.FAILED.value,
                    created_by="empty-owner-1",
                ),
            ]
        )
        await db.commit()

    csrf = generate_csrf_token()
    headers = {"X-CSRF-Token": csrf, "Origin": "http://testserver"}
    app.dependency_overrides[get_api_key] = lambda: "test-key"
    app.dependency_overrides[get_current_user_from_header] = lambda: user
    app.dependency_overrides[require_permission("export", "create")] = lambda: user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            for pid in (proj_empty, proj_pending):
                for fmt in ("pdf", "excel", "xlsx", "csv", "json", "cim-xml"):
                    resp = await client.post(f"/api/v1/export/{pid}/{fmt}", headers=headers)
                    assert resp.status_code == 409, f"{pid}/{fmt} returned {resp.status_code}: {resp.text}"
                    assert "NO_STUDY_RESULTS" in resp.text
    finally:
        app.dependency_overrides.clear()
        async with async_session() as db:
            from sqlalchemy import delete

            await db.execute(delete(StudyResult).where(StudyResult.project_id.in_([proj_empty, proj_pending])))
            await db.execute(delete(Project).where(Project.id.in_([proj_empty, proj_pending])))
            await db.commit()
