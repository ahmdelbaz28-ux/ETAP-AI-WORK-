"""Real PostgreSQL integration & concurrency tests for Study Persistence & Re-Run.

Run with Docker / local PostgreSQL via ``POSTGRES_TEST_URL`` (defaults to the local
``etap-pg-test`` test container on ``localhost:54329``). Never mocks the database or
replaces PostgreSQL concurrency with SQLite. Never skips silently when invoked.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch

import pytest

# 2026-12-24: requires a live PostgreSQL server (see test_maker_checker_postgresql.py).
pytestmark = pytest.mark.database_required
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.auth import User, _create_access_token
from api.csrf import generate_csrf_token
from api.dependencies import CurrentUser
from api.models.solver_parameters import ProjectSolverParameters
from api.projects import Project, StudyResult
from api.services.study_execution_service import execute_study_re_run
from api.study_versions import StudyVersion, VersionCreateRequest, create_version, rollback_version
from api.tenants import Tenant

PG_TEST_URL = os.environ.get(
    "POSTGRES_TEST_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:54329/etap_test",
)


def _sample_system_dict() -> dict[str, Any]:
    return {
        "buses": [
            {
                "bus_id": 1,
                "voltage_magnitude": 1.05,
                "voltage_angle": 0.0,
                "base_kv": 13.8,
                "bus_type": "slack",
                "generation_power_real": 50.0,
                "generation_power_imag": 20.0,
            },
            {
                "bus_id": 2,
                "voltage_magnitude": 1.0,
                "voltage_angle": 0.0,
                "base_kv": 13.8,
                "bus_type": "pq",
                "generation_power_real": 0.0,
                "generation_power_imag": 0.0,
            },
        ],
        "lines": [
            {
                "line_id": 1,
                "from_bus_id": 1,
                "to_bus_id": 2,
                "r1": 0.01,
                "x1": 0.05,
                "bshunt1": 0.0,
            }
        ],
        "transformers": [],
        "generators": [],
        "loads": [
            {
                "load_id": 1,
                "bus_id": 2,
                "active_power": 30.0,
                "reactive_power": 10.0,
            }
        ],
    }


def _upgrade_pg_to_head_sync() -> None:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", PG_TEST_URL)
    old_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = PG_TEST_URL
    try:
        command.upgrade(cfg, "head")
    finally:
        if old_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_db_url


@pytest.fixture
async def pg_session_factory():
    """Apply Alembic migrations to head on real PostgreSQL and yield session factory."""
    await asyncio.to_thread(_upgrade_pg_to_head_sync)
    engine = create_async_engine(
        PG_TEST_URL,
        echo=False,
        pool_size=25,
        max_overflow=15,
    )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield engine, factory
    finally:
        await engine.dispose()


async def _seed_pg_fixtures(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[str, str, str, CurrentUser, CurrentUser]:
    """Create isolated tenant + user + project + cross-tenant user rows in PostgreSQL."""
    suffix = uuid.uuid4().hex[:8]
    tenant_a = f"t_pg_a_{suffix}"
    tenant_b = f"t_pg_b_{suffix}"
    user_a_id = f"u_pg_a_{suffix}"
    user_b_id = f"u_pg_b_{suffix}"
    proj_id = f"proj_pg_{suffix}"

    async with factory() as session:
        session.add_all(
            [
                Tenant(id=tenant_a, name=f"PG Tenant A {suffix}", slug=f"pg-a-{suffix}"),
                Tenant(id=tenant_b, name=f"PG Tenant B {suffix}", slug=f"pg-b-{suffix}"),
                User(
                    id=user_a_id,
                    tenant_id=tenant_a,
                    username=f"pg_user_a_{suffix}",
                    email=f"pg_a_{suffix}@etap.test",
                    password_hash="hashed-not-used",
                    role="engineer",
                    is_active=True,
                    account_status="active",
                ),
                User(
                    id=user_b_id,
                    tenant_id=tenant_b,
                    username=f"pg_user_b_{suffix}",
                    email=f"pg_b_{suffix}@etap.test",
                    password_hash="hashed-not-used",
                    role="engineer",
                    is_active=True,
                    account_status="active",
                ),
                Project(
                    id=proj_id,
                    tenant_id=tenant_a,
                    name=f"PG Test Substation {suffix}",
                    description="PostgreSQL concurrency test project",
                    system_config=_sample_system_dict(),
                    created_by=user_a_id,
                ),
            ]
        )
        await session.commit()

    cu_a = CurrentUser(
        user_id=user_a_id,
        username=f"pg_user_a_{suffix}",
        email=f"pg_a_{suffix}@etap.test",
        role="engineer",
        tenant_id=tenant_a,
    )
    cu_b = CurrentUser(
        user_id=user_b_id,
        username=f"pg_user_b_{suffix}",
        email=f"pg_b_{suffix}@etap.test",
        role="engineer",
        tenant_id=tenant_b,
    )
    return tenant_a, tenant_b, proj_id, cu_a, cu_b


async def _cleanup_pg_fixtures(
    factory: async_sessionmaker[AsyncSession],
    proj_id: str,
    user_ids: list[str],
    tenant_ids: list[str],
) -> None:
    async with factory() as session:
        await session.execute(delete(StudyVersion).where(StudyVersion.project_id == proj_id))
        await session.execute(delete(StudyResult).where(StudyResult.project_id == proj_id))
        await session.execute(
            delete(ProjectSolverParameters).where(ProjectSolverParameters.project_id == proj_id)
        )
        await session.execute(delete(Project).where(Project.id == proj_id))
        await session.execute(delete(User).where(User.id.in_(user_ids)))
        await session.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
        await session.commit()


@asynccontextmanager
async def _bind_api_database_to_pg(pg_engine, pg_factory):
    import api.database as db_mod

    orig_engine = db_mod.engine
    orig_session = db_mod.async_session
    orig_factory = db_mod.async_session_factory
    db_mod.engine = pg_engine
    db_mod.async_session = pg_factory
    db_mod.async_session_factory = pg_factory
    try:
        yield
    finally:
        db_mod.engine = orig_engine
        db_mod.async_session = orig_session
        db_mod.async_session_factory = orig_factory


@pytest.mark.asyncio
async def test_pg_migrations_head_and_study_results_result_id_column(pg_session_factory) -> None:
    """Migrations reach Alembic script head and include study_results.result_id + project unique constraint."""
    from api.database_migrations import get_head_revision

    engine, _factory = pg_session_factory
    expected_head = get_head_revision()
    async with engine.connect() as conn:
        rev_row = await conn.execute(text("SELECT version_num FROM alembic_version"))
        versions = [r[0] for r in rev_row.fetchall()]
        assert expected_head and expected_head in versions

        def _inspect_pg(sync_conn):
            insp = sa.inspect(sync_conn)
            cols = {c["name"] for c in insp.get_columns("study_results")}
            uqs = {u.get("name") for u in insp.get_unique_constraints("study_versions")}
            return cols, uqs

        cols, uqs = await conn.run_sync(_inspect_pg)
        assert "result_id" in cols
        assert "uq_study_version_project_num" in uqs


@pytest.mark.asyncio
async def test_pg_rerun_single_http_200_and_cross_tenant_404(pg_session_factory) -> None:
    """POST /api/v1/studies/re-run succeeds 200 on PG and blocks cross-tenant 404 before save_solver_params."""
    engine, factory = pg_session_factory
    tenant_a, tenant_b, proj_id, cu_a, cu_b = await _seed_pg_fixtures(factory)
    try:
        from api.routes import app

        async with _bind_api_database_to_pg(engine, factory):
            token_a = _create_access_token(
                cu_a.user_id, role=cu_a.role, tenant_id=tenant_a
            )
            token_b = _create_access_token(
                cu_b.user_id, role=cu_b.role, tenant_id=tenant_b
            )
            csrf = generate_csrf_token()
            headers_a = {
                "Authorization": f"Bearer {token_a}",
                "X-CSRF-Token": csrf,
                "Origin": "http://testserver",
            }
            headers_b = {
                "Authorization": f"Bearer {token_b}",
                "X-CSRF-Token": csrf,
                "Origin": "http://testserver",
            }
            headers_sp = {
                "X-CSRF-Token": csrf,
                "Origin": "http://testserver",
            }
            api_key = os.environ.get("ENGINEERING_SERVICE_API_KEY", "")
            if api_key:
                headers_a["X-API-Key"] = api_key
                headers_b["X-API-Key"] = api_key
                headers_sp["X-API-Key"] = api_key

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
                # 1. Cross-tenant caller MUST receive 404 and leave solver_params untouched
                r_bad = await client.post(
                    "/api/v1/studies/re-run",
                    json={
                        "project_id": proj_id,
                        "tool": "load_flow",
                        "parameters": {"max_iterations": 99},
                    },
                    headers=headers_b,
                )
                assert r_bad.status_code == 404, r_bad.text

                # 2. X-API-Key-only service principal without JWT MUST fail closed (403)
                r_sp = await client.post(
                    "/api/v1/studies/re-run",
                    json={
                        "project_id": proj_id,
                        "tool": "load_flow",
                        "parameters": {"max_iterations": 88},
                    },
                    headers=headers_sp,
                )
                assert r_sp.status_code == 403, r_sp.text

                async with factory() as verify_db:
                    sp = await verify_db.get(ProjectSolverParameters, proj_id)
                    assert sp is None
                    cnt_res = await verify_db.scalar(
                        select(func.count()).select_from(StudyResult).where(StudyResult.project_id == proj_id)
                    )
                    assert cnt_res == 0

                # 3. Authorized owner succeeds 200
                r_ok = await client.post(
                    "/api/v1/studies/re-run",
                    json={
                        "project_id": proj_id,
                        "tool": "load_flow",
                        "parameters": {"max_iterations": 45, "convergence_tolerance": 1e-5},
                    },
                    headers=headers_a,
                )
                assert r_ok.status_code == 200, r_ok.text
                body = r_ok.json()
                assert body["success"] is True
                assert body["version_number"] == 1

                async with factory() as verify_db:
                    sp = await verify_db.get(ProjectSolverParameters, proj_id)
                    assert sp is not None
                    assert sp.max_iterations == 45
                    sr = await verify_db.get(StudyResult, body["study_id"])
                    assert sr is not None and sr.tenant_id == tenant_a
                    sv = (
                        await verify_db.execute(
                            select(StudyVersion).where(
                                StudyVersion.project_id == proj_id,
                                StudyVersion.version_number == 1,
                            )
                        )
                    ).scalar_one_or_none()
                    assert sv is not None and sv.study_id == body["study_id"]
    finally:
        await _cleanup_pg_fixtures(factory, proj_id, [cu_a.user_id, cu_b.user_id], [tenant_a, tenant_b])


@pytest.mark.asyncio
async def test_pg_rerun_10_concurrent_requests_sequential_versions_no_500(pg_session_factory) -> None:
    """10 concurrent execute_study_re_run calls on PG produce 1..10 with zero duplicates or orphans."""
    _engine, factory = pg_session_factory
    tenant_a, tenant_b, proj_id, cu_a, cu_b = await _seed_pg_fixtures(factory)
    try:

        async def _worker(idx: int) -> dict[str, Any]:
            tool = "load_flow" if idx % 2 == 0 else "short_circuit"
            params = (
                {"max_iterations": 30 + idx, "convergence_tolerance": 1e-5}
                if tool == "load_flow"
                else {"fault_type": "three_phase", "bus_id": 2}
            )
            async with factory() as db:
                return await execute_study_re_run(
                    project_id=proj_id,
                    tool=tool,
                    params=params,
                    user=cu_a,
                    db=db,
                )

        results = await asyncio.gather(*[_worker(i) for i in range(10)])
        versions = sorted(r["version_number"] for r in results)
        assert versions == list(range(1, 11)), f"Expected 1..10 without gaps/dups, got {versions}"

        async with factory() as verify_db:
            study_rows = (
                await verify_db.execute(select(StudyResult).where(StudyResult.project_id == proj_id))
            ).scalars().all()
            version_rows = (
                await verify_db.execute(
                    select(StudyVersion)
                    .where(StudyVersion.project_id == proj_id)
                    .order_by(StudyVersion.version_number)
                )
            ).scalars().all()
            assert len(study_rows) == 10
            assert len(version_rows) == 10
            assert [v.version_number for v in version_rows] == list(range(1, 11))
            study_ids = {s.id for s in study_rows}
            version_study_ids = {v.study_id for v in version_rows}
            assert study_ids == version_study_ids
    finally:
        await _cleanup_pg_fixtures(factory, proj_id, [cu_a.user_id, cu_b.user_id], [tenant_a, tenant_b])


@pytest.mark.asyncio
async def test_pg_create_version_and_rollback_version_concurrent_savepoint(pg_session_factory) -> None:
    """Concurrent create_version & rollback_version share project-scoped allocator with savepoints."""
    _engine, factory = pg_session_factory
    tenant_a, tenant_b, proj_id, cu_a, cu_b = await _seed_pg_fixtures(factory)
    study_id = str(uuid.uuid4())
    try:
        async with factory() as db:
            db.add(
                StudyResult(
                    id=study_id,
                    tenant_id=tenant_a,
                    project_id=proj_id,
                    study_type="load_flow",
                    status="completed",
                    config={"base_mva": 100.0},
                    results={"converged": True},
                    created_by=cu_a.user_id,
                )
            )
            await db.commit()

        async def _create_worker(idx: int):
            async with factory() as db:
                ver = await create_version(
                    project_id=proj_id,
                    study_id=study_id,
                    body=VersionCreateRequest(label=f"Snap {idx}"),
                    db=db,
                    user=cu_a,
                )
                await db.commit()
                return ver

        created = await asyncio.gather(*[_create_worker(i) for i in range(5)])
        assert sorted(v.version_number for v in created) == [1, 2, 3, 4, 5]

        target_v1_id = min(created, key=lambda v: v.version_number).id

        async def _rollback_worker():
            async with factory() as db:
                res = await rollback_version(
                    project_id=proj_id,
                    study_id=study_id,
                    version_id=target_v1_id,
                    db=db,
                    user=cu_a,
                )
                await db.commit()
                return res

        rollbacks = await asyncio.gather(*[_rollback_worker() for _ in range(3)])
        assert sorted(r["audit_snapshot_version"] for r in rollbacks) == [6, 7, 8]
    finally:
        await _cleanup_pg_fixtures(factory, proj_id, [cu_a.user_id, cu_b.user_id], [tenant_a, tenant_b])


@pytest.mark.asyncio
async def test_pg_rerun_atomic_rollback_on_failure_leaves_zero_partial_rows(pg_session_factory) -> None:
    """If version persistence fails unrecoverably, solver_params & StudyResult roll back atomically."""
    _engine, factory = pg_session_factory
    tenant_a, tenant_b, proj_id, cu_a, cu_b = await _seed_pg_fixtures(factory)
    try:
        with patch(
            "api.services.study_execution_service.get_next_revision_number",
            side_effect=RuntimeError("simulated_allocator_crash"),
        ):
            async with factory() as db:
                with pytest.raises(RuntimeError, match="simulated_allocator_crash"):
                    await execute_study_re_run(
                        project_id=proj_id,
                        tool="load_flow",
                        params={"max_iterations": 77},
                        user=cu_a,
                        db=db,
                    )
                await db.rollback()

        async with factory() as verify_db:
            assert await verify_db.get(ProjectSolverParameters, proj_id) is None
            res_cnt = await verify_db.scalar(
                select(func.count()).select_from(StudyResult).where(StudyResult.project_id == proj_id)
            )
            ver_cnt = await verify_db.scalar(
                select(func.count()).select_from(StudyVersion).where(StudyVersion.project_id == proj_id)
            )
            assert res_cnt == 0
            assert ver_cnt == 0
    finally:
        await _cleanup_pg_fixtures(factory, proj_id, [cu_a.user_id, cu_b.user_id], [tenant_a, tenant_b])
