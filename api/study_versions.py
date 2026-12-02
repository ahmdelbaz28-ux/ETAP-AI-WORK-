"""
api/study_versions.py — Version Control for Studies.

Provides:
- StudyVersion model with diff tracking
- Rollback capabilities
- Side-by-side comparison API
- Changelog tracking

Exposes endpoints under ``/api/v1/studies/{study_id}/versions``:
* ``GET  /``                    — List versions
* ``POST /``                    — Create version (snapshot)
* ``GET  /{version_id}``        — Get version details
* ``POST /{version_id}/rollback`` — Rollback to version
* ``GET  /{v1}/compare/{v2}``   — Compare two versions
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    JSON,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    desc,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base, get_db
from api.dependencies import (
    CurrentUser,
    get_api_key,
)
from api.rbac import require_permission

_MSG_VERSION_NOT_FOUND = "Version not found"


class StudyVersion(Base):
    """A snapshot of a study at a point in time."""

    __tablename__ = "study_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "version_number", name="uq_study_version_project_num"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    study_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    config_snapshot: Mapped[dict] = mapped_column(
        JSON, nullable=False
    )  # Full study config at this version
    results_snapshot: Mapped[Optional[dict]] = mapped_column(
        JSON, nullable=True
    )  # Results at this version
    diff_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # What changed
    input_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    output_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )


class VersionCreateRequest(BaseModel):
    label: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=2000)


class VersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    study_id: str
    project_id: str
    version_number: int
    label: str | None = None
    description: str | None = None
    config_snapshot: dict | None = None
    diff_summary: str | None = None
    input_hash: str | None = None
    output_hash: str | None = None
    created_by: str = ""
    created_at: datetime | None = None


class VersionListResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    versions: list[VersionResponse]
    total: int


class CompareResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    version_a: VersionResponse
    version_b: VersionResponse
    config_diff: dict[str, Any]
    results_diff: dict[str, Any] | None = None


router = APIRouter(
    prefix="/api/v1/projects", tags=["Study Versions"], dependencies=[Depends(get_api_key)]
)  # SECURITY AUDIT R7-1

# ─── CRUD coverage note (audit 2026-08-01) ─────────────────────────────────
# Routes: GET /{project_id}/studies/{study_id}/versions (list),
#         POST .../versions (create snapshot),
#         GET .../versions/{version_id} (detail),
#         POST .../versions/{version_id}/rollback (restore),
#         GET .../versions/{v1}/compare/{v2} (diff).
# Status: COMPLETE for the versions subresource. Parent study CRUD lives in
# api/studies.py and the upstream engineering service — do not duplicate here.


async def _get_study_result(
    project_id: str,
    study_id: str,
    db: AsyncSession,
    user: CurrentUser | None = None,
) -> Any:
    """Get study result from database with tenant and project-status validation."""
    from api.projects import Project, ProjectStatus, StudyResult

    proj_result = await db.execute(select(Project).where(Project.id == project_id))
    project = proj_result.scalar_one_or_none()
    if project is None or getattr(project, "status", None) == ProjectStatus.DELETED.value:
        raise HTTPException(status_code=404, detail="Project not found")
    if user and user.tenant_id and project.tenant_id and project.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail="Project not found")

    result = await db.execute(
        select(StudyResult).where(
            StudyResult.id == study_id,
            StudyResult.project_id == project_id,
        )
    )
    study = result.scalar_one_or_none()
    if study is None:
        raise HTTPException(status_code=404, detail="Study not found")
    if user and user.tenant_id and study.tenant_id and study.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail="Study not found")
    return study


@router.get(
    "/{project_id}/studies/{study_id}/versions",
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — insufficient permissions"},
        404: {"description": "Project or study not found"},
    },
)
async def list_versions(
    project_id: str,
    study_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("studies", "read")),
):
    """List all versions for a study."""
    await _get_study_result(project_id, study_id, db, user=user)

    stmt = select(StudyVersion).where(
        StudyVersion.study_id == study_id,
        StudyVersion.project_id == project_id,
    )
    if user.tenant_id:
        stmt = stmt.where(
            (StudyVersion.tenant_id == user.tenant_id) | (StudyVersion.tenant_id.is_(None))
        )
    result = await db.execute(stmt.order_by(desc(StudyVersion.version_number)))
    versions = result.scalars().all()

    if not versions:
        return VersionListResponse(versions=[], total=0)

    return VersionListResponse(
        versions=[
            VersionResponse(
                id=str(v.id),
                study_id=v.study_id,
                project_id=v.project_id,
                version_number=v.version_number,
                label=v.label,
                description=v.description,
                diff_summary=v.diff_summary,
                created_by=v.created_by,
                created_at=v.created_at,
            )
            for v in versions
        ],
        total=len(versions),
    )


@router.post(
    "/{project_id}/studies/{study_id}/versions",
    status_code=201,
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — insufficient permissions"},
        404: {"description": "Project or study not found"},
    },
)
async def create_version(
    project_id: str,
    study_id: str,
    body: VersionCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("studies", "update")),
):
    """Create a new version snapshot of a study."""
    study = await _get_study_result(project_id, study_id, db, user=user)

    from api.pe_stamp import _compute_data_hash
    from api.services.study_execution_service import (
        begin_nested_savepoint,
        get_next_revision_number,
    )

    # 5x retry with savepoints (begin_nested) + shared project-scoped FOR UPDATE allocator
    max_retries = 5
    version = None
    cfg_hash = _compute_data_hash(study.config or {})
    res_hash = _compute_data_hash(study.results) if study.results is not None else None
    for attempt in range(max_retries):
        version_number = await get_next_revision_number(db, project_id)
        candidate = StudyVersion(
            id=str(uuid.uuid4()),
            tenant_id=user.tenant_id,
            study_id=study_id,
            project_id=project_id,
            version_number=version_number,
            label=body.label or f"Version {version_number}",
            description=body.description,
            config_snapshot=study.config or {},
            results_snapshot=study.results,
            input_hash=cfg_hash,
            output_hash=res_hash,
            created_by=user.user_id,
        )
        try:
            async with begin_nested_savepoint(db):
                db.add(candidate)
                await db.flush()
            version = candidate
            await db.refresh(version)
            break
        except IntegrityError:
            if attempt == max_retries - 1:
                raise
            await asyncio.sleep(0.01 * (attempt + 1))

    if version is None:  # pragma: no cover - defensive guard
        raise HTTPException(status_code=409, detail="Failed to allocate unique study version")

    return VersionResponse(
        id=str(version.id),
        study_id=version.study_id,
        project_id=version.project_id,
        version_number=version.version_number,
        label=version.label,
        description=version.description,
        created_by=version.created_by,
        created_at=version.created_at,
    )


@router.get(
    "/{project_id}/studies/{study_id}/versions/{version_id}",
    responses={
        403: {"description": "Forbidden — insufficient permissions"},
        404: {"description": "Version not found"},
    },
)
async def get_version(
    project_id: str,
    study_id: str,
    version_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("studies", "read")),
):
    """Get version details."""
    await _get_study_result(project_id, study_id, db, user=user)
    result = await db.execute(
        select(StudyVersion).where(
            StudyVersion.id == version_id,
            StudyVersion.study_id == study_id,
            StudyVersion.project_id == project_id,
        )
    )
    v = result.scalar_one_or_none()
    if v is None:
        raise HTTPException(status_code=404, detail=_MSG_VERSION_NOT_FOUND)
    if user.tenant_id and v.tenant_id and v.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail=_MSG_VERSION_NOT_FOUND)

    return VersionResponse(
        id=str(v.id),
        study_id=v.study_id,
        project_id=v.project_id,
        version_number=v.version_number,
        label=v.label,
        description=v.description,
        config_snapshot=v.config_snapshot,
        diff_summary=v.diff_summary,
        created_by=v.created_by,
        created_at=v.created_at,
    )


@router.post(
    "/{project_id}/studies/{study_id}/versions/{version_id}/rollback",
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — insufficient permissions"},
        404: {"description": "Version not found"},
    },
)
async def rollback_version(
    project_id: str,
    study_id: str,
    version_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("studies", "update")),
):
    """Rollback a study to a specific version with audit trail preservation."""
    study = await _get_study_result(project_id, study_id, db, user=user)

    result = await db.execute(
        select(StudyVersion).where(
            StudyVersion.id == version_id,
            StudyVersion.study_id == study_id,
            StudyVersion.project_id == project_id,
        )
    )
    version = result.scalar_one_or_none()
    if version is None:
        raise HTTPException(status_code=404, detail=_MSG_VERSION_NOT_FOUND)

    if user.tenant_id and version.tenant_id and version.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail=_MSG_VERSION_NOT_FOUND)

    from api.services.study_execution_service import (
        begin_nested_savepoint,
        get_next_revision_number,
    )

    # Finding 15: Create an audit snapshot of current state before rollback using
    # shared project-scoped FOR UPDATE allocator and savepoints (begin_nested).
    max_retries = 5
    audit_version_number = 1
    orig_config = study.config or {}
    orig_results = study.results
    target_config = version.config_snapshot
    target_results = version.results_snapshot
    target_version_number = version.version_number

    for attempt in range(max_retries):
        audit_version_number = await get_next_revision_number(db, project_id)
        pre_rollback_version = StudyVersion(
            id=str(uuid.uuid4()),
            tenant_id=user.tenant_id,
            study_id=study_id,
            project_id=project_id,
            version_number=audit_version_number,
            label=f"Pre-rollback snapshot (before restoring v{target_version_number})",
            description=f"Automated audit snapshot before rolling back to version {target_version_number}",
            config_snapshot=orig_config,
            results_snapshot=orig_results,
            diff_summary=f"Rolled back to v{target_version_number} by {user.user_id}",
            created_by=user.user_id,
        )
        try:
            async with begin_nested_savepoint(db):
                db.add(pre_rollback_version)
                study.config = target_config
                study.results = target_results
                db.add(study)
                await db.flush()
            break
        except IntegrityError:
            if attempt == max_retries - 1:
                raise
            await asyncio.sleep(0.01 * (attempt + 1))

    # Re-verify target version still exists prior to returning metadata
    verify_ver = await db.execute(
        select(StudyVersion).where(
            StudyVersion.id == version_id,
            StudyVersion.study_id == study_id,
            StudyVersion.project_id == project_id,
        )
    )
    refetched = verify_ver.scalar_one_or_none()
    if refetched is not None:
        target_version_number = refetched.version_number

    return {
        "message": f"Study rolled back to version {target_version_number}",
        "version": target_version_number,
        "audit_snapshot_version": audit_version_number,
    }


@router.get(
    "/{project_id}/studies/{study_id}/versions/{v1}/compare/{v2}",
    response_model=CompareResponse,
    responses={
        403: {"description": "Forbidden — insufficient permissions"},
        404: {"description": "Version not found"},
    },
)
async def compare_versions(
    project_id: str,
    study_id: str,
    v1: str,
    v2: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("studies", "read")),
):
    """Compare two versions of a study."""
    await _get_study_result(project_id, study_id, db, user=user)

    result_a = await db.execute(
        select(StudyVersion).where(StudyVersion.id == v1, StudyVersion.study_id == study_id)
    )
    result_b = await db.execute(
        select(StudyVersion).where(StudyVersion.id == v2, StudyVersion.study_id == study_id)
    )
    va = result_a.scalar_one_or_none()
    vb = result_b.scalar_one_or_none()
    if not va or not vb:
        raise HTTPException(status_code=404, detail=_MSG_VERSION_NOT_FOUND)

    if user.tenant_id and (
        (va.tenant_id and va.tenant_id != user.tenant_id)
        or (vb.tenant_id and vb.tenant_id != user.tenant_id)
    ):
        raise HTTPException(status_code=404, detail=_MSG_VERSION_NOT_FOUND)

    def compute_diff(a: dict, b: dict) -> dict:
        diff = {}
        all_keys = set(a.keys()) | set(b.keys())
        for key in all_keys:
            av = json.dumps(a.get(key), default=str, sort_keys=True)
            bv = json.dumps(b.get(key), default=str, sort_keys=True)
            if av != bv:
                diff[key] = {"from": a.get(key), "to": b.get(key)}
        return diff

    return CompareResponse(
        version_a=VersionResponse(
            id=str(va.id),
            study_id=va.study_id,
            project_id=va.project_id,
            version_number=va.version_number,
            label=va.label,
            description=va.description,
            created_by=va.created_by,
            created_at=va.created_at,
        ),
        version_b=VersionResponse(
            id=str(vb.id),
            study_id=vb.study_id,
            project_id=vb.project_id,
            version_number=vb.version_number,
            label=vb.label,
            description=vb.description,
            created_by=vb.created_by,
            created_at=vb.created_at,
        ),
        config_diff=compute_diff(va.config_snapshot, vb.config_snapshot),
        results_diff=compute_diff(va.results_snapshot or {}, vb.results_snapshot or {}),
    )
