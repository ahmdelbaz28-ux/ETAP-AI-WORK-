"""
api/projects.py — Power-system project CRUD router.

Exposes the following endpoints under the ``/api/v1/projects`` prefix:

* ``POST /``                       — Create a new project
* ``GET /``                        — List projects (paginated, filterable by status)
* ``GET /{project_id}``            — Get a single project by ID
* ``PUT /{project_id}``            — Update a project
* ``DELETE /{project_id}``         — Soft-delete a project
* ``POST /{project_id}/studies``   — Run a study on a saved project config
* ``GET /{project_id}/studies``    — List study results for a project

All mutating endpoints require a valid JWT. Listing and reading endpoints
accept either a JWT or a valid ``X-API-Key`` header.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

UTC = timezone.utc  # noqa: UP017

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base
from compat import StrEnum

router = APIRouter(prefix="/api/v1/projects", tags=["Projects"])


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ProjectStatus(StrEnum):
    """Allowed values for project status."""

    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class StudyType(StrEnum):
    """Supported power-system study types."""

    LOAD_FLOW = "load_flow"
    SHORT_CIRCUIT = "short_circuit"
    ARC_FLASH = "arc_flash"
    HARMONIC = "harmonic"
    MOTOR_STARTING = "motor_starting"
    PROTECTION_COORDINATION = "protection_coordination"
    OPTIMAL_POWER_FLOW = "optimal_power_flow"
    STABILITY = "stability"


class StudyStatus(StrEnum):
    """Execution status of a study run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# SQLAlchemy ORM models
# ---------------------------------------------------------------------------


class Project(Base):
    """Persisted power-system project."""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    system_config: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=ProjectStatus.ACTIVE.value)


class StudyResult(Base):
    """Persisted study result linked to a project."""

    __tablename__ = "study_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    project_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    study_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=StudyStatus.PENDING.value)
    config: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    results: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)


# ---------------------------------------------------------------------------
# Pydantic v2 schemas — Projects
# ---------------------------------------------------------------------------


class ProjectCreateRequest(BaseModel):
    """Payload for ``POST /api/v1/projects``."""

    model_config = ConfigDict(strict=False)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    system_config: dict[str, Any] | None = None


class ProjectUpdateRequest(BaseModel):
    """Payload for ``PUT /api/v1/projects/{project_id}``."""

    model_config = ConfigDict(strict=False)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    system_config: dict[str, Any] | None = None
    status: ProjectStatus | None = None

    @field_validator("status")
    @classmethod
    def reject_deleted_status(cls, v: ProjectStatus | None) -> ProjectStatus | None:
        """Prevent setting status to 'deleted' via the update endpoint."""
        if v == ProjectStatus.DELETED:
            raise ValueError("Use DELETE endpoint to soft-delete a project")
        return v


class ProjectResponse(BaseModel):
    """Public project representation returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None = None
    system_config: dict[str, Any] | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    created_by: str
    status: str
    tenant_id: str | None = None


class ProjectListResponse(BaseModel):
    """Paginated project list response."""

    model_config = ConfigDict(from_attributes=True)

    projects: list[ProjectResponse]
    total: int
    page: int
    page_size: int


# ---------------------------------------------------------------------------
# Pydantic v2 schemas — Studies
# ---------------------------------------------------------------------------


class StudyRunRequest(BaseModel):
    """Payload for ``POST /api/v1/projects/{project_id}/studies``."""

    model_config = ConfigDict(strict=False)

    study_type: StudyType
    config: dict[str, Any] | None = None


class StudyResultResponse(BaseModel):
    """Public study result representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    study_type: str
    status: str
    config: dict[str, Any] | None = None
    results: dict[str, Any] | None = None
    error_message: str | None = None
    created_at: datetime | None = None
    completed_at: datetime | None = None
    created_by: str
    tenant_id: str | None = None


class StudyListResponse(BaseModel):
    """Paginated list of study results for a project."""

    model_config = ConfigDict(from_attributes=True)

    studies: list[StudyResultResponse]
    total: int
    page: int
    page_size: int


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/projects", tags=["Projects"])


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
#
# These endpoints were previously declared in the module docstring but never
# implemented — the router was created with no routes, causing the frontend
# to receive 404 on every /api/v1/projects call. The implementation below
# provides the minimal CRUD surface the React UI needs.
#
# Auth model:
#   - Listing and reading endpoints accept EITHER a JWT Bearer token OR an
#     X-API-Key header. The get_api_key dependency handles this bypass
#     (see api/dependencies.py).
#   - Mutating endpoints (POST/PUT/DELETE) require a valid JWT via the
#     CurrentUser dependency.


try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

from fastapi import Depends, HTTPException, Query, status  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from api._messages import (  # noqa: E402
    MSG_PROJECT_ALREADY_DELETED,
    MSG_PROJECT_DELETED,
    MSG_PROJECT_NOT_FOUND,
)
from api.auth import CurrentUserDep  # noqa: E402
from api.database import get_db  # noqa: E402
from api.dependencies import (  # noqa: E402
    CurrentUser,
    PaginationParams,
    get_api_key,
    get_optional_current_user_from_header,
    pagination_params,
)

DbDep = Annotated[AsyncSession, Depends(get_db)]
ApiKeyDep = Annotated[str, Depends(get_api_key)]
UserDep = CurrentUserDep
OptionalUserDep = Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)]


@router.get(
    "",
    response_model=ProjectListResponse,
    summary="List projects",
)
@router.get(
    "/",
    response_model=ProjectListResponse,
    summary="List projects (trailing slash)",
    include_in_schema=False,
)
async def list_projects(
    pagination: Annotated[PaginationParams, Depends(pagination_params)],
    db: DbDep,
    user: UserDep,
    status_filter: Annotated[
        ProjectStatus | None, Query(alias="status", description="Filter by status")
    ] = None,
) -> Any:
    """Return a paginated, filterable list of power-system projects.

    Security Fix V-07 (Phase 2): Projects are now scoped to the
    authenticated user's tenant. Non-admin users see only their own
    projects within their tenant. Admins see all projects in their
    tenant. RLS provides additional DB-level enforcement on PostgreSQL.
    """
    from api.auth import _DEFAULT_TENANT_ID

    effective_tenant = user.tenant_id or _DEFAULT_TENANT_ID
    _tenant_filter = Project.tenant_id == effective_tenant
    if user.role == "admin":
        base_query = select(Project).where(
            Project.status != ProjectStatus.DELETED,
            _tenant_filter,
        )
    else:
        base_query = select(Project).where(
            Project.status != ProjectStatus.DELETED,
            _tenant_filter,
            Project.created_by == str(user.user_id),
        )

    if status_filter is not None:
        base_query = base_query.where(Project.status == status_filter.value)

    count_query = select(func.count()).select_from(base_query.subquery())
    count_result = await db.execute(count_query)
    total = count_result.scalar_one()

    if total == 0:
        return ProjectListResponse(
            projects=[],
            total=0,
            page=1,
            page_size=pagination.page_size,
        )

    result = await db.execute(
        base_query.order_by(Project.updated_at.desc())
        .offset(pagination.offset)
        .limit(pagination.page_size),
    )
    projects = result.scalars().all()

    return ProjectListResponse(
        projects=[ProjectResponse.model_validate(p) for p in projects],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project",
)
@router.post(
    "/",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project (trailing slash)",
    include_in_schema=False,
)
async def create_project(
    body: ProjectCreateRequest,
    db: DbDep,
    user: UserDep,
) -> Any:
    """Create a new power-system project."""
    # V-07: users without a tenant are assigned the platform default tenant
    # (same value registration uses). PostgreSQL enforces NOT NULL on
    # projects.tenant_id (migration 008), so we must never insert NULL.
    from api.auth import _DEFAULT_TENANT_ID

    project = Project(
        id=str(uuid.uuid4()),
        tenant_id=user.tenant_id or _DEFAULT_TENANT_ID,
        name=body.name,
        description=body.description,
        system_config=body.system_config,
        status=ProjectStatus.ACTIVE.value,
        created_by=str(user.user_id),
    )
    db.add(project)
    await db.flush()
    await db.refresh(project)
    return ProjectResponse.model_validate(project)


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Get a single project",
)
async def get_project(
    project_id: str,
    db: DbDep,
    user: UserDep,
) -> Any:
    """Return a single project by ID.

    Security Fix V-07: Users can only access their own projects.
    Admins can access any project within their tenant.
    """
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if project.status == ProjectStatus.DELETED.value:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=MSG_PROJECT_DELETED)

    # V-07: Tenant isolation — prevent cross-tenant IDOR even for admins
    from api.auth import _DEFAULT_TENANT_ID

    effective_tenant = user.tenant_id or _DEFAULT_TENANT_ID
    if project.tenant_id and project.tenant_id != effective_tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if user.role != "admin" and project.created_by != str(user.user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    return ProjectResponse.model_validate(project)


@router.put(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Update a project",
)
async def update_project(
    project_id: str,
    body: ProjectUpdateRequest,
    db: DbDep,
    user: UserDep,
) -> Any:
    """Update a project's name, description, or system config.

    Security Fix V-07: Only the project owner or admin can update.
    """
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    # V-07: Tenant isolation — prevent cross-tenant IDOR even for admins
    from api.auth import _DEFAULT_TENANT_ID

    effective_tenant = user.tenant_id or _DEFAULT_TENANT_ID
    if project.tenant_id and project.tenant_id != effective_tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if user.role != "admin" and project.created_by != str(user.user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    if body.name is not None:
        project.name = body.name
    if body.description is not None:
        project.description = body.description
    if body.system_config is not None:
        project.system_config = body.system_config
    project.updated_at = datetime.now(UTC)
    db.add(project)
    await db.flush()
    await db.refresh(project)
    return ProjectResponse.model_validate(project)


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_200_OK,
    summary="Soft-delete a project",
)
async def delete_project(
    project_id: str,
    db: DbDep,
    user: UserDep,
) -> dict:
    """Soft-delete a project by setting status to 'deleted'.

    Security Fix V-07: Only the project owner or admin can delete.
    """
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if project.status == ProjectStatus.DELETED.value:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=MSG_PROJECT_ALREADY_DELETED)

    # V-07: Tenant isolation — prevent cross-tenant IDOR even for admins
    from api.auth import _DEFAULT_TENANT_ID

    effective_tenant = user.tenant_id or _DEFAULT_TENANT_ID
    if project.tenant_id and project.tenant_id != effective_tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if user.role != "admin" and project.created_by != str(user.user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    project.status = ProjectStatus.DELETED.value
    project.updated_at = datetime.now(UTC)
    db.add(project)
    await db.flush()
    return {"message": "Project soft-deleted successfully", "project_id": project_id}


# ---------------------------------------------------------------------------
# Study endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/{project_id}/studies",
    response_model=StudyResultResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Run a study on a project",
)
async def run_project_study(
    project_id: str,
    body: StudyRunRequest,
    db: DbDep,
    user: UserDep,
) -> Any:
    """Create a study result record for a project.

    Security Fix V-07: Only the project owner or admin can run studies.
    """
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if project.status == ProjectStatus.DELETED.value:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=MSG_PROJECT_DELETED)

    # V-07: Tenant isolation — prevent cross-tenant IDOR even for admins
    if user.tenant_id and project.tenant_id and project.tenant_id != user.tenant_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if user.role != "admin" and project.created_by != str(user.user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    from api.auth import _DEFAULT_TENANT_ID  # V-07: default tenant fallback

    study = StudyResult(
        id=str(uuid.uuid4()),
        tenant_id=user.tenant_id
        or _DEFAULT_TENANT_ID,  # V-07: never NULL (migration 008 NOT NULL on Postgres)
        project_id=project_id,
        study_type=body.study_type.value,
        status=StudyStatus.PENDING.value,
        config=body.config,
        created_by=str(user.user_id),
    )
    db.add(study)
    await db.flush()
    await db.refresh(study)
    return StudyResultResponse.model_validate(study)


@router.get(
    "/{project_id}/studies",
    response_model=StudyListResponse,
    summary="List study results for a project",
)
async def list_project_studies(
    project_id: str,
    db: DbDep,
    user: UserDep,  # V-07: Require authentication
    pagination: Annotated[PaginationParams, Depends(pagination_params)],
) -> Any:
    """Return a paginated list of study results for a project.

    Security Fix V-07: Only the project owner or admin can list studies.
    """
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    # V-07: Tenant isolation — prevent cross-tenant IDOR even for admins
    if user.tenant_id and project.tenant_id and project.tenant_id != user.tenant_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    if user.role != "admin" and project.created_by != str(user.user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)

    count_query = (
        select(func.count()).select_from(StudyResult).where(StudyResult.project_id == project_id)
    )
    count_result = await db.execute(count_query)
    total = count_result.scalar_one()

    result = await db.execute(
        select(StudyResult)
        .where(StudyResult.project_id == project_id)
        .order_by(StudyResult.created_at.desc())
        .offset(pagination.offset)
        .limit(pagination.page_size),
    )
    studies = result.scalars().all()

    return StudyListResponse(
        studies=[StudyResultResponse.model_validate(s) for s in studies],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )
