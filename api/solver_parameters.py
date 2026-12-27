"""
api/solver_parameters.py — Solver Parameters Management API.

Provides CRUD endpoints for managing power-flow solver parameters that
control convergence behaviour and iteration limits.

Exposes endpoints under the ``/api/v1/studies/parameters`` prefix:

* ``GET  /``  — Retrieve current solver parameters
* ``POST /``  — Create / overwrite all solver parameters
* ``PUT  /``  — Partially update individual solver parameters

Parameters are held in an in-memory store (module-level dict) and
persist across requests for the lifetime of the process.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.database import get_db
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
    get_optional_current_user_from_header,
)
from api.services.solver_parameter_service import (
    DEFAULT_CONVERGENCE_TOLERANCE,
    load_solver_params,
    save_solver_params,
)

logger = logging.getLogger(__name__)


def _require_solver_config_admin(user: Optional[CurrentUser]) -> Optional[CurrentUser]:
    """Authorize a mutation of the GLOBAL solver-parameter record.

    F-1adcbce0c7: the global record is shared by every project/tenant, so
    overwriting it is an admin-level operation. Allowed: a JWT ``admin`` user,
    or a service-to-service API-key caller with no user identity (the same
    trusted credential that gates this router via ``get_api_key``). Any
    authenticated non-admin user is rejected with 403.
    """
    if user is None:
        return None  # API-key-only service caller (trusted internal credential)
    if getattr(user, "role", "") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required to modify global solver parameters",
        )
    return user


async def _enforce_project_parameter_access(
    project_id: str, user: CurrentUser, db: AsyncSession
) -> None:
    """Enforce tenant/ownership scoping for project-scoped solver parameters.

    F-1adcbce0c7: mirrors ``_enforce_project_access`` (api/projects.py) so a
    caller can only read/write parameters of a project in their own tenant
    that they own (admins stay tenant-scoped). Unknown or foreign projects
    return 404 (no existence disclosure).
    """
    from sqlalchemy import select as _select

    from api.projects import Project, _enforce_project_access

    result = await db.execute(_select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    _enforce_project_access(project, user)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class SolverParametersBase(BaseModel):
    """Base model with shared solver-parameter field definitions."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    convergence_tolerance: float = Field(
        default=1e-5,
        ge=1e-6,
        le=1e-3,
        description=(
            "Convergence tolerance for the power-flow solver. "
            "Smaller values yield more precise results at the cost of "
            "additional iterations. Range: 1e-6 to 1e-3."
        ),
    )
    max_iterations: int = Field(
        default=50,
        ge=10,
        le=200,
        description=(
            "Maximum number of iterations the solver will attempt before "
            "declaring non-convergence. Range: 10 to 200."
        ),
    )


class SolverParametersCreate(BaseModel):
    """Request body for creating/overwriting all solver parameters."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    convergence_tolerance: Optional[float] = Field(default=None, ge=1e-6, le=1e-3)
    solver_convergence_tolerance: Optional[float] = Field(default=None, ge=1e-6, le=1e-3)
    max_iterations: int = Field(default=50, ge=10, le=200)


class SolverParametersUpdate(BaseModel):
    """Request body for partially updating solver parameters."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    convergence_tolerance: Optional[float] = Field(
        default=None,
        ge=1e-6,
        le=1e-3,
        description="Updated convergence tolerance (1e-6 to 1e-3).",
    )
    solver_convergence_tolerance: Optional[float] = Field(
        default=None,
        ge=1e-6,
        le=1e-3,
        description="Updated convergence tolerance (1e-6 to 1e-3).",
    )
    max_iterations: Optional[int] = Field(
        default=None,
        ge=10,
        le=200,
        description="Updated maximum iterations (10 to 200).",
    )


class SolverParametersResponse(BaseModel):
    """Response model returned by all solver-parameter endpoints."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    convergence_tolerance: float = Field(default=1e-5, ge=1e-6, le=1e-3)
    solver_convergence_tolerance: float = Field(default=1e-5, ge=1e-6, le=1e-3)
    max_iterations: int = Field(default=50, ge=10, le=200)


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(
    prefix="/api/v1/studies/parameters",
    tags=["studies", "parameters"],
    dependencies=[Depends(get_api_key)],
)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("", response_model=SolverParametersResponse, include_in_schema=False)
@router.get(
    "/",
    response_model=SolverParametersResponse,
    summary="Get current solver parameters",
    description="Returns the current solver parameters from the database.",
)
async def fetch_global_parameters(
    db: AsyncSession = Depends(get_db),
) -> SolverParametersResponse:
    """Retrieve the current solver parameters."""
    data = await load_solver_params(None, db)
    return SolverParametersResponse(**data)


@router.post("", response_model=SolverParametersResponse, include_in_schema=False)
@router.post(
    "/",
    response_model=SolverParametersResponse,
    status_code=status.HTTP_200_OK,
    summary="Create / overwrite solver parameters",
    description="Creates or completely replaces all solver parameters in the database.",
)
async def create_global_parameters(
    body: SolverParametersCreate,
    db: AsyncSession = Depends(get_db),
    user: Optional[CurrentUser] = Depends(get_optional_current_user_from_header),
) -> SolverParametersResponse:
    """Create or overwrite all solver parameters at once.

    F-1adcbce0c7: admin/service-only — the global record is shared by every
    project and tenant.
    """
    _require_solver_config_admin(user)
    tol = (
        body.convergence_tolerance
        if body.convergence_tolerance is not None
        else body.solver_convergence_tolerance
    )
    payload = {
        "convergence_tolerance": tol if tol is not None else DEFAULT_CONVERGENCE_TOLERANCE,
        "max_iterations": body.max_iterations,
    }
    data = await save_solver_params(None, payload, db)
    logger.info("Solver parameters overwritten in DB: %s", data)
    return SolverParametersResponse(**data)


@router.put("", response_model=SolverParametersResponse, include_in_schema=False)
@router.put(
    "/",
    response_model=SolverParametersResponse,
    summary="Partially update solver parameters",
    description=(
        "Updates only the solver parameters provided in the request body. "
        "Omitted fields retain their current values."
    ),
)
async def update_global_parameters(
    body: SolverParametersUpdate,
    db: AsyncSession = Depends(get_db),
    user: Optional[CurrentUser] = Depends(get_optional_current_user_from_header),
) -> SolverParametersResponse:
    """Partially update individual solver parameters.

    F-1adcbce0c7: admin/service-only — the global record is shared by every
    project and tenant.
    """
    _require_solver_config_admin(user)
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one parameter must be provided for update.",
        )
    current = await load_solver_params(None, db)
    tol = updates.get("convergence_tolerance") or updates.get("solver_convergence_tolerance")
    if tol is not None:
        current["convergence_tolerance"] = tol
        current["solver_convergence_tolerance"] = tol
    if "max_iterations" in updates:
        current["max_iterations"] = updates["max_iterations"]

    data = await save_solver_params(None, current, db)
    logger.info("Solver parameters updated in DB: %s", data)
    return SolverParametersResponse(**data)


@router.get(
    "/{project_id}",
    summary="Get solver parameters for a specific project",
    description="Returns the solver parameters stored for a specific project ID, falling back to defaults.",
)
async def fetch_project_parameters(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
) -> SolverParametersResponse:
    """Retrieve solver parameters scoped to a specific project.

    F-1adcbce0c7: project access is tenant/ownership scoped — callers can
    only read parameters for their own (or, for admins, their tenant's)
    projects.
    """
    await _enforce_project_parameter_access(project_id, user, db)
    data = await load_solver_params(project_id, db)
    return SolverParametersResponse(**data)


@router.put(
    "/{project_id}",
    summary="Partially update solver parameters for a specific project",
    description="Updates only the solver parameters provided for a specific project.",
)
async def update_project_parameters(
    project_id: str,
    body: SolverParametersUpdate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
) -> SolverParametersResponse:
    """Partially update solver parameters for a specific project.

    F-1adcbce0c7: project access is tenant/ownership scoped — callers can
    only write parameters for their own (or, for admins, their tenant's)
    projects.
    """
    await _enforce_project_parameter_access(project_id, user, db)
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one parameter must be provided for update.",
        )
    current = await load_solver_params(project_id, db)
    tol = updates.get("convergence_tolerance") or updates.get("solver_convergence_tolerance")
    if tol is not None:
        current["convergence_tolerance"] = tol
        current["solver_convergence_tolerance"] = tol
    if "max_iterations" in updates:
        current["max_iterations"] = updates["max_iterations"]

    data = await save_solver_params(project_id, current, db)
    clean_project_id = str(project_id).replace("\r", "").replace("\n", "")[:64]
    logger.info("Project %s solver parameters updated in DB: %s", clean_project_id, data)
    return SolverParametersResponse(**data)

