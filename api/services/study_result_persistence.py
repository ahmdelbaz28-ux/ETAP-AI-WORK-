"""Canonical StudyResult + ResultStore persistence and authorization helper.

Single source of truth used by BOTH ``api/studies.py`` (``/api/v1/studies/run``)
and ``hf-space/app.py`` (``/api/v1/studies/run``) so both runtimes:
1. Validate project ownership and strict tenant isolation BEFORE running any
   solver or persisting any database rows (never leaking via ``tenant_id IS NULL``
   and never allowing ``X-API-Key`` service principals to inject into user projects).
2. Persist study summaries to ``ResultStore`` (returning ``result_id``/``resultId``)
   AND write durable ``StudyResult`` SQL rows linked to that ``result_id``.
3. Emit ``PERSISTENCE_WARNING`` strictly on actual persistence failure, never on
   successful persistence.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api._messages import MSG_PROJECT_NOT_FOUND
from api.database import async_session
from api.dependencies import CurrentUser
from api.projects import Project, ProjectStatus, StudyResult, StudyStatus, _enforce_project_access

logger = logging.getLogger("engineering_service")

UTC = timezone.utc

PERSISTENCE_WARNING_MESSAGE = (
    "PERSISTENCE_WARNING: Calculation completed successfully, "
    "but saving results to durable history failed."
)


def _resolve_effective_user_tenant(user: CurrentUser) -> str:
    from api.auth import _DEFAULT_TENANT_ID

    return (getattr(user, "tenant_id", None) or "").strip() or _DEFAULT_TENANT_ID


async def _fetch_authorized_project(
    db: AsyncSession,
    project_id: str,
    *,
    user: Optional[CurrentUser] = None,
    api_key: str = "",
) -> Optional[Project]:
    """Load an active project if it exists and verify strict tenant/owner access.

    Returns ``None`` when no SQL ``Project`` row exists for ``project_id`` (so
    callers do not create orphaned ``StudyResult`` rows). Raises HTTP 404 when
    the project is soft-deleted or belongs to another tenant / unauthorized owner.
    """
    res = await db.execute(select(Project).where(Project.id == project_id))
    project = res.scalar_one_or_none()
    if project is None:
        return None
    if getattr(project, "status", None) == ProjectStatus.DELETED.value:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    if user is not None:
        _enforce_project_access(project, user)
        from api.auth import _DEFAULT_TENANT_ID

        eff_tenant = _resolve_effective_user_tenant(user)
        # Never permit tenant_id IS NULL leakage across non-default tenants unless owned directly.
        if (
            getattr(project, "tenant_id", None) is None
            and eff_tenant != _DEFAULT_TENANT_ID
            and getattr(project, "created_by", None) != str(user.user_id)
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=MSG_PROJECT_NOT_FOUND,
            )
        return project

    # X-API-Key service principal or unauthenticated call: strictly bind to isolated
    # service tenant and creator — NEVER match Project.tenant_id.is_(None) or impersonate.
    from api.shared_handlers import resolve_trusted_identity

    sp_user, sp_tenant, _sp_role = resolve_trusted_identity(user=None, api_key=api_key)
    if (
        not sp_tenant
        or getattr(project, "tenant_id", None) != sp_tenant
        or getattr(project, "created_by", None) != sp_user
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_PROJECT_NOT_FOUND,
        )
    return project


async def validate_study_project_access(
    project_id: Optional[str],
    *,
    user: Optional[CurrentUser] = None,
    api_key: str = "",
    db: Optional[AsyncSession] = None,
) -> Optional[Project]:
    """Pre-flight project authorization check before running ``/studies/run``."""
    clean_pid = str(project_id or "").strip()
    if not clean_pid:
        return None

    if db is not None:
        return await _fetch_authorized_project(db, clean_pid, user=user, api_key=api_key)

    async with async_session() as session:
        return await _fetch_authorized_project(session, clean_pid, user=user, api_key=api_key)


async def persist_canonical_study_result(
    *,
    tenant_id: str,
    project_id: Optional[str],
    created_by: Optional[str],
    study_type: str,
    parameters: Optional[Dict[str, Any]],
    data: Optional[Dict[str, Any]],
    success: bool,
    status_label: str = "completed",
    provider: str = "native",
    warnings: Optional[list[str]] = None,
    errors: Optional[list[str]] = None,
    execution_time_sec: float = 0.0,
    trace_id: str = "",
    reference: str = "",
    user: Optional[CurrentUser] = None,
    api_key: str = "",
    db: Optional[AsyncSession] = None,
) -> Dict[str, Any]:
    """Persist study summary into ResultStore AND durable SQL ``StudyResult`` when project-linked.

    Returns a normalized outcome dict:
    ``result_id``, ``study_result_id``, ``persisted``, ``persistence_status``,
    ``persistence_error``, ``persistence_warning``.
    """
    clean_pid = str(project_id or "").strip() or None
    eff_tenant = str(tenant_id or "").strip()
    if not eff_tenant and user is not None:
        eff_tenant = _resolve_effective_user_tenant(user)
    if not eff_tenant:
        from api.shared_handlers import resolve_trusted_identity

        eff_user, eff_tenant, _ = resolve_trusted_identity(user=user, api_key=api_key)
        created_by = created_by or eff_user

    summary_payload: Dict[str, Any] = {
        "study_type": study_type,
        "status": status_label,
        "provider": provider or "native",
        "data": data if isinstance(data, dict) else {},
        "warnings": list(warnings or []),
        "errors": list(errors or []),
        "execution_time_sec": execution_time_sec,
    }
    if trace_id:
        summary_payload["trace_id"] = trace_id
    if reference:
        summary_payload["reference"] = reference

    # Pre-check project authorization if a project_id was passed so no ResultStore/SQL
    # artifact is written for an unauthorized cross-tenant project.
    authorized_project: Optional[Project] = None
    if clean_pid:
        authorized_project = await validate_study_project_access(
            clean_pid, user=user, api_key=api_key, db=db
        )

    result_id: Optional[str] = None
    rs_error: Optional[str] = None
    try:
        # Dynamic import preserves unit-test monkeypatching on api.results_store.persist_study_result.
        from api.results_store import persist_study_result

        rs_id = await persist_study_result(
            tenant_id=eff_tenant or "default",
            project_id=clean_pid,
            created_by=created_by,
            summary_json=summary_payload,
        )
        if rs_id:
            result_id = str(rs_id)
        else:
            rs_error = "ResultStore returned no result_id"
    except Exception as exc:
        logger.warning(
            "study_result_persist_failed study_type=%s err=%s",
            study_type,
            exc,
            extra={"trace_id": trace_id},
        )
        rs_error = f"Result persistence failed: {exc}"

    study_result_id: Optional[str] = None
    sql_error: Optional[str] = None
    if authorized_project is not None:
        try:
            async def _write_sql(session: AsyncSession) -> str:
                # Re-verify inside the write transaction cleanly (fail-closed)
                proj = await _fetch_authorized_project(
                    session, clean_pid or authorized_project.id, user=user, api_key=api_key
                )
                if proj is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND
                    )
                now_utc = datetime.now(UTC)
                row_id = str(uuid.uuid4())
                row_tenant = proj.tenant_id or eff_tenant
                row_creator = (created_by or "").strip() or getattr(proj, "created_by", "system")
                err_msg = "; ".join(str(e) for e in (errors or [])) or None
                study_row = StudyResult(
                    id=row_id,
                    tenant_id=row_tenant,
                    project_id=proj.id,
                    study_type=study_type,
                    status=StudyStatus.COMPLETED.value if success else StudyStatus.FAILED.value,
                    config=parameters if isinstance(parameters, dict) else {},
                    results=data if isinstance(data, dict) else {},
                    error_message=err_msg,
                    result_id=result_id,
                    created_by=row_creator,
                    created_at=now_utc,
                    completed_at=now_utc,
                )
                session.add(study_row)
                await session.commit()
                return row_id

            if db is not None:
                study_result_id = await _write_sql(db)
            else:
                async with async_session() as session:
                    study_result_id = await _write_sql(session)
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception(
                "study_result_sql_persist_failed project_id=%s err=%s",
                clean_pid,
                exc,
                extra={"trace_id": trace_id},
            )
            sql_error = f"Durable SQL persistence failed: {exc}"

    failure_reasons = [err for err in (rs_error, sql_error) if err]
    if failure_reasons:
        combined_err = "; ".join(failure_reasons)
        return {
            "result_id": None if rs_error else result_id,
            "resultId": None if rs_error else result_id,
            "study_result_id": study_result_id,
            "persisted": False,
            "persistence_status": "failed",
            "persistence_error": combined_err,
            "persistence_warning": PERSISTENCE_WARNING_MESSAGE,
        }

    return {
        "result_id": result_id,
        "resultId": result_id,
        "study_result_id": study_result_id,
        "persisted": True,
        "persistence_status": "persisted",
        "persistence_error": None,
        "persistence_warning": None,
    }
