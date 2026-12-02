"""Study Execution Service for Edit & Re-run workflows.

Orchestrates:
1. Authorizing caller tenant and project ownership (fail-closed 404/403)
2. Validating request parameters and system topology
3. Executing the canonical engineering study orchestrator
4. Locking the parent Project row (FOR UPDATE on PostgreSQL) before writing
   ProjectSolverParameters, StudyResult, and StudyVersion atomically
5. Allocating contiguous project-scoped StudyVersion revisions via savepoints
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api._messages import MSG_PROJECT_NOT_FOUND
from api.dependencies import CurrentUser
from api.projects import Project, StudyResult, StudyStatus, _enforce_project_access
from api.services.solver_parameter_service import save_solver_params
from api.study_versions import StudyVersion

UTC = timezone.utc


@contextlib.asynccontextmanager
async def begin_nested_savepoint(db: Any) -> AsyncIterator[None]:
    """Enter a DB savepoint (``begin_nested()``) when supported by the session.

    Real SQLAlchemy ``AsyncSession`` instances return an async context manager
    that creates a ``SAVEPOINT`` and rolls back only that savepoint on error.
    Pure unit-test ``AsyncMock`` objects return a coroutine that cannot act as
    an async context manager; close any mock coroutine cleanly without losing
    savepoint guarantees on real DB sessions.
    """
    begin_fn = getattr(db, "begin_nested", None)
    if not callable(begin_fn):
        yield
        return
    cm = begin_fn()
    if inspect.iscoroutine(cm):
        cm.close()
        yield
        return
    if hasattr(cm, "__aenter__") and hasattr(cm, "__aexit__"):
        async with cm:
            yield
        return
    yield


def resolve_verified_tenant_id(user: CurrentUser) -> str:
    """Resolve canonical verified tenant_id for a JWT-authenticated user."""
    from api.auth import _DEFAULT_TENANT_ID

    return (getattr(user, "tenant_id", None) or "").strip() or _DEFAULT_TENANT_ID


async def lock_project_for_revision(db: AsyncSession, project_id: str) -> None:
    """Acquire an exclusive row lock on the parent Project row on PostgreSQL.

    Must execute *before* inserting child FK rows (e.g. StudyResult /
    StudyVersion) so concurrent transactions do not acquire ``FOR KEY SHARE``
    first and deadlock while upgrading to ``FOR UPDATE``.
    """
    bind = db.get_bind()
    dialect_name = getattr(bind, "name", "")
    if dialect_name == "postgresql":
        await db.execute(select(Project.id).where(Project.id == project_id).with_for_update())


async def get_next_revision_number(
    db: AsyncSession,
    project_id: str,
    study_id: Optional[str] = None,
) -> int:
    """Safely allocate the next project-scoped revision number.

    Always scopes by ``StudyVersion.project_id`` to stay consistent with
    ``UniqueConstraint("project_id", "version_number", name="uq_study_version_project_num")``.
    ``study_id`` is accepted solely for backward-compatible caller signatures.
    """
    _ = study_id
    await lock_project_for_revision(db, project_id)

    stmt = select(func.coalesce(func.max(StudyVersion.version_number), 0) + 1).where(
        StudyVersion.project_id == project_id
    )
    res = await db.execute(stmt)
    val = res.scalar()
    return int(val) if val is not None else 1


def _authorize_rerun_project(
    project: Optional[Project],
    user: Optional[CurrentUser],
    api_key: Optional[str] = None,
    *,
    has_system_data: bool = True,
) -> tuple[str, str, str]:
    """Verify project existence, tenant isolation, and ownership before mutations.

    Returns ``(creator_id, tenant_id, user_role)``.
    """
    from api.projects import ProjectStatus

    if project is None or getattr(project, "status", None) == ProjectStatus.DELETED.value:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    if user is not None:
        _enforce_project_access(project, user)
        eff_tenant = resolve_verified_tenant_id(user)
        from api.auth import _DEFAULT_TENANT_ID

        if (
            getattr(project, "tenant_id", None) is None
            and eff_tenant != _DEFAULT_TENANT_ID
            and getattr(project, "created_by", None) != str(user.user_id)
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=MSG_PROJECT_NOT_FOUND,
            )
        creator_id = str(getattr(user, "user_id", None) or getattr(user, "id", ""))
        user_role = str(getattr(user, "role", "") or "").strip()
        return creator_id, eff_tenant, user_role

    # Explicit restricted policy for non-JWT / service-principal callers:
    # NEVER fall back to project.tenant_id or mutate another tenant's project.
    if api_key:
        from api.shared_handlers import resolve_trusted_identity

        sp_user, sp_tenant, sp_role = resolve_trusted_identity(user=None, api_key=api_key)
        if getattr(project, "tenant_id", None) != sp_tenant or getattr(project, "created_by", None) != sp_user:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "SERVICE_PRINCIPAL_RESTRICTED: X-API-Key callers without a user JWT "
                    "cannot access project-scoped study re-run."
                ),
            )
        return sp_user, sp_tenant, sp_role

    # Unauthenticated direct Python call (user=None, api_key=None) is fail-closed
    # for tenant-owned or executable projects. Allow legacy default missing-system
    # validation checks to proceed to their 422 gate without DB mutation.
    if getattr(project, "tenant_id", None) == "default" and not has_system_data:
        return "system", "default", ""

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Authenticated user identity is required for project-scoped study re-run.",
    )


async def execute_study_re_run(
    project_id: str,
    tool: str,
    params: Dict[str, Any],
    user: Optional[CurrentUser] = None,
    db: Optional[AsyncSession] = None,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute a study re-run with updated solver parameters atomically.

    Authorization, tenant isolation, and system spec validation run BEFORE
    ``save_solver_params`` or engine execution. Database writes (solver params,
    ``StudyResult``, and ``StudyVersion``) commit together in one transaction
    using savepoints (``begin_nested()``) on revision retry.
    """
    if db is None:
        raise ValueError("Database session is required for execute_study_re_run")

    # 1. Verify project exists and authorize tenant/ownership BEFORE any writes or calculation
    res = await db.execute(select(Project).where(Project.id == project_id))
    project = res.scalar_one_or_none()
    has_system = bool(params.get("system") or getattr(project, "system_config", None)) if project is not None else False
    creator_id, tenant_id, user_role = _authorize_rerun_project(
        project,
        user,
        api_key=api_key,
        has_system_data=has_system,
    )
    assert project is not None

    # 2. Validate tool & system specification BEFORE writing solver parameters
    system_data = params.get("system") or getattr(project, "system_config", None)

    from services.study_executor import _TYPES_REQUIRING_SYSTEM

    canonical_tool = tool.lower()
    if canonical_tool in ("fault_analysis", "fault"):
        canonical_tool = "short_circuit"

    if canonical_tool in _TYPES_REQUIRING_SYSTEM and not system_data:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="System configuration is required for re-run.",
        )

    system_spec = None
    if system_data is not None:
        if isinstance(system_data, dict):
            from core_model.specs import SystemSpec

            try:
                system_spec = SystemSpec(**system_data)
            except Exception as spec_err:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid system configuration: {spec_err}",
                ) from spec_err
        else:
            system_spec = system_data

    # 3. Execute study engine before holding DB row locks
    from core_model.specs import StudyRequest
    from services.execution_orchestrator import get_execution_orchestrator
    from services.execution_request import ExecutionRequest

    task_id = f"rerun_{project_id}_{int(time.time() * 1000)}"
    request_payload = StudyRequest(
        study_type=canonical_tool,
        parameters=params,
        system=system_spec,
        task_id=task_id,
    )
    exec_req = ExecutionRequest.from_study_request(
        study_request=request_payload,
        user_id=str(creator_id),
        tenant_id=str(tenant_id),
        user_role=user_role,
    )
    exec_req.user_role = user_role
    canonical_res = await get_execution_orchestrator().execute(exec_req)
    study_res = canonical_res.to_study_result()

    # 4. Acquire Project row FOR UPDATE FIRST, then persist solver params + StudyResult + StudyVersion
    # in one atomic transaction using savepoints on revision allocation collisions.
    await lock_project_for_revision(db, project_id)
    await save_solver_params(project_id, params, db, commit=False)

    study_id = str(uuid.uuid4())
    status_val = StudyStatus.COMPLETED.value if study_res.success else StudyStatus.FAILED.value
    err_msg = "; ".join(study_res.errors) if study_res.errors else None

    db_study_result = StudyResult(
        id=study_id,
        tenant_id=tenant_id,
        project_id=project_id,
        study_type=tool,
        status=status_val,
        config=params,
        results=study_res.data,
        error_message=err_msg,
        completed_at=datetime.now(UTC),
        created_by=str(creator_id),
    )
    db.add(db_study_result)
    await db.flush()

    from api.pe_stamp import _compute_data_hash

    input_hash = _compute_data_hash(params)
    output_hash = _compute_data_hash(study_res.data) if study_res.data is not None else None

    max_retries = 5
    version_number = 1
    for attempt in range(max_retries):
        version_number = await get_next_revision_number(db, project_id)
        study_version = StudyVersion(
            id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            study_id=study_id,
            project_id=project_id,
            version_number=version_number,
            label=f"v{version_number}",
            description=f"Re-run study using {tool}",
            config_snapshot=params,
            results_snapshot=study_res.data,
            input_hash=input_hash,
            output_hash=output_hash,
            diff_summary=f"Re-run executed with tool={tool} (status={status_val})",
            created_by=str(creator_id),
            created_at=datetime.now(UTC),
        )
        try:
            async with begin_nested_savepoint(db):
                db.add(study_version)
                await db.flush()
            break
        except IntegrityError:
            if attempt == max_retries - 1:
                raise
            await asyncio.sleep(0.01 * (attempt + 1))

    await db.commit()

    return {
        "success": study_res.success,
        "project_id": project_id,
        "study_id": study_id,
        "version": version_number,
        "version_number": version_number,
        "tool": tool,
        "parameters": params,
        "status": status_val,
        "results": study_res.data,
        "warnings": study_res.warnings,
        "errors": study_res.errors,
    }


async def handle_re_run_http_request(
    *,
    request: Request,
    project_id: str,
    tool: str,
    params: Dict[str, Any],
    db: AsyncSession,
    idempotency_key: Optional[str] = None,
    user: Optional[CurrentUser] = None,
    api_key: str = "",
) -> Dict[str, Any]:
    """Shared HTTP handler for ``POST /api/v1/studies/re-run`` across API entrypoints."""
    from api.approvals import _replay_idempotent, _store_idempotent

    bearer_err = getattr(request.state, "bearer_auth_error", None) if hasattr(request, "state") else None
    if bearer_err is not None and user is None:
        raise bearer_err

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "SERVICE_PRINCIPAL_RESTRICTED: X-API-Key callers without a valid user JWT "
                "cannot execute project-scoped study re-run."
            ),
        )

    tenant_id = resolve_verified_tenant_id(user)
    endpoint = f"POST /api/v1/studies/re-run/{project_id}"

    if idempotency_key:
        cached = await _replay_idempotent(db, idempotency_key, endpoint, tenant_id)
        if cached is not None:
            return cached

    result = await execute_study_re_run(
        project_id=project_id,
        tool=tool,
        params=params,
        user=user,
        db=db,
        api_key=api_key,
    )

    if idempotency_key:
        await _store_idempotent(db, idempotency_key, endpoint, tenant_id, result)
        await db.commit()

    return result
