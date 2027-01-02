"""api/network_import.py — network import from the interface (launch phase 1, item 2).

A network is imported as JSON or CSV in the published template (``etap-network-import/1``),
previewed with every error located and explained, then saved only after an explicit approval
of what was previewed:

    POST /api/v1/projects/{project_id}/network/preview   {"format": "json" | "csv", "content": "..."}
    POST /api/v1/projects/{project_id}/network/commit    {"format", "content", "import_hash", "approved": true}

Nothing is defaulted. A missing, unknown or unit-carrying field is reported with its location
and a suggestion (``services/network_import.py``). The preview returns the fingerprint
(``import_hash``) of the network it showed; the save refuses other content (409), an invalid
network (422) and a save without the approval flag (428). Only the project owner or an
administrator reaches the handler (``_load_owned_project``: 404 for anyone else).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from api._messages import MSG_PROJECT_NOT_FOUND
from api.auth import CurrentUser, get_current_user_from_header
from api.database import get_db
from api.export import _load_owned_project
from services.network_import import FORMATS, parse_network

router = APIRouter(prefix="/api/v1/projects/{project_id}/network", tags=["Network import"])

DbDep = Annotated[AsyncSession, Depends(get_db)]
UserDep = Annotated[CurrentUser, Depends(get_current_user_from_header)]

MSG_APPROVAL_REQUIRED = (
    "The previewed network must be approved before it is saved (approved: true)."
)
MSG_HASH_MISMATCH = (
    "The content changed after the preview; preview it again and approve what is shown."
)


class NetworkPreviewRequest(BaseModel):
    format: str = Field(..., description="File format of the content: json or csv.")
    content: str = Field(..., min_length=1, description="The file content, UTF-8.")

    @field_validator("format")
    @classmethod
    def _format_is_known(cls, value: str) -> str:
        fmt = str(value or "").strip().lower()
        if fmt not in FORMATS:
            raise ValueError(f"format must be one of {', '.join(FORMATS)}, got {value!r}.")
        return fmt


class NetworkCommitRequest(NetworkPreviewRequest):
    import_hash: str = Field(
        ..., min_length=64, max_length=64, description="The fingerprint returned by the preview."
    )
    approved: bool = Field(..., description="True once the user approved the previewed network.")


class NetworkPreviewResponse(BaseModel):
    valid: bool
    format: str
    errors: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    summary: dict[str, Any]
    import_hash: str | None
    system_config: dict[str, Any] | None


class NetworkCommitResponse(BaseModel):
    saved: bool
    project_id: str
    import_hash: str
    summary: dict[str, Any]


@router.post(
    "/preview",
    response_model=NetworkPreviewResponse,
    summary="Preview a network file (JSON or CSV) with every error located",
)
async def preview_network(
    project_id: str,
    body: NetworkPreviewRequest,
    db: DbDep,
    user: UserDep,
) -> dict[str, Any]:
    """Parse the content strictly; the project is checked first so the answer concerns the caller's project."""
    await _load_owned_project(project_id, user, db)
    return parse_network(body.format, body.content).as_dict()


@router.post(
    "/commit",
    response_model=NetworkCommitResponse,
    summary="Save the approved network into the project after a matching preview",
)
async def commit_network(
    project_id: str,
    body: NetworkCommitRequest,
    db: DbDep,
    user: UserDep,
) -> dict[str, Any]:
    project = await _load_owned_project(project_id, user, db)
    if body.approved is not True:
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED, detail=MSG_APPROVAL_REQUIRED
        )
    result = parse_network(body.format, body.content)
    if not result.valid or result.system_config is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=result.as_dict()
        )
    if result.import_hash != body.import_hash:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=MSG_HASH_MISMATCH)
    if not hasattr(project, "system_config"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=MSG_PROJECT_NOT_FOUND)
    project.system_config = result.system_config
    project.updated_at = datetime.now(UTC)
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return {
        "saved": True,
        "project_id": project.id,
        "import_hash": result.import_hash,
        "summary": result.summary,
    }
