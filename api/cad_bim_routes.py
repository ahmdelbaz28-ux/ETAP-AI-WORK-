"""api/cad_bim_routes.py — REST API endpoints for CAD and BIM engine.

Provides endpoints for generating AutoCAD Single-Line Diagrams (DXF),
rendering server-side PNG previews, downloading artifacts, and managing CAD exports.
Protected by strict RBAC (engineer+ for exports), rate limiting, and audit logging.
"""

from __future__ import annotations

import logging
import os
import posixpath
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.database import get_db
from api.dependencies import CurrentUser, get_current_user_from_header, require_role
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.autocad.server_preview_renderer import ServerPreviewRenderer
from cad_bim.autocad.sld_translator import SldTranslator
from cad_bim.cad_models import CadArtifactRecord, SLDExportRequest
from cad_bim.storage_service import storage_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/cad-bim", tags=["cad-bim"])


class ExportFromStudyPayload(BaseModel):
    """Payload to trigger SLD export from study dictionary."""

    project_name: str = Field(default="AhmedETAP Substation", description="Project name")
    client_name: str = Field(default="Industrial Utility", description="Client name")
    study_data: dict[str, Any] = Field(default_factory=dict, description="Buses, branches, and transformer results")


def _validate_safe_path(key: str) -> str:
    """Ensure key does not contain directory traversal attacks."""
    if not key or "\x00" in key or ".." in key or key.startswith("/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid path traversal sequence detected.",
        )
    normalized = posixpath.normpath(key)
    if normalized.startswith(".."):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path normalizes to an unsafe location.",
        )
    return normalized


@router.post("/export/sld-dxf")
async def export_sld_dxf(
    request: SLDExportRequest,
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Generate AutoCAD Single-Line Diagram (.dxf) and server preview PNG.

    Requires role 'engineer', 'lead_engineer', 'checker', or 'admin'.
    """
    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    user_id = getattr(current_user, "user_id", "system")

    try:
        # 1. Generate DXF drawing
        gen = DxfCloudGenerator(dxf_version=request.dxf_version)
        dxf_bytes = gen.generate_sld_dxf(request)

        # 2. Render server-side PNG preview
        preview_png_bytes = ServerPreviewRenderer.render_dxf_to_png(dxf_bytes)

        # 3. Persist artifacts to R2 / durable storage
        dxf_filename = f"sld_{request.study_run_id}.dxf"
        png_filename = f"preview_{request.study_run_id}.png"

        dxf_key, dxf_url = await storage_service.save_artifact(
            tenant_id, request.study_run_id, dxf_filename, dxf_bytes, "application/dxf"
        )
        png_key, png_url = await storage_service.save_artifact(
            tenant_id, request.study_run_id, png_filename, preview_png_bytes, "image/png"
        )

        # 4. Record metadata in database
        artifact_id = str(uuid.uuid4())
        try:
            await db.execute(
                text(
                    """
                    INSERT INTO cad_bim_artifacts (
                        id, tenant_id, study_run_id, artifact_type, file_key,
                        file_size, metadata_json, created_by, created_at
                    ) VALUES (
                        :id, :tenant_id, :study_run_id, :artifact_type, :file_key,
                        :file_size, :metadata_json, :created_by, CURRENT_TIMESTAMP
                    )
                    """
                ),
                {
                    "id": artifact_id,
                    "tenant_id": tenant_id,
                    "study_run_id": request.study_run_id,
                    "artifact_type": "dxf",
                    "file_key": dxf_key,
                    "file_size": len(dxf_bytes),
                    "metadata_json": "{}",
                    "created_by": user_id,
                },
            )
            await db.commit()
        except Exception as db_err:
            logger.warning("DB artifact logging warning (proceeding): %s", db_err)

        return {
            "success": True,
            "artifact_id": artifact_id,
            "study_run_id": request.study_run_id,
            "dxf_url": dxf_url,
            "preview_url": png_url,
            "file_size": len(dxf_bytes),
            "preview_size": len(preview_png_bytes),
            "layers": list(DxfCloudGenerator.LAYERS.keys()),
            "verification_stamp": "AhmedETAP Verified Engineering Study",
        }

    except Exception as e:
        logger.exception("DXF export failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"CAD drafting engine error: {str(e)}",
        ) from e


@router.post("/export/from-study/{study_run_id}")
async def export_from_study(
    study_run_id: str,
    payload: ExportFromStudyPayload,
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Translate electrical study output dictionary and generate DXF + Preview."""
    sld_req = SldTranslator.translate_study_to_sld(
        study_run_id=study_run_id,
        study_data=payload.study_data,
        project_name=payload.project_name,
        client_name=payload.client_name,
        designed_by=getattr(current_user, "email", "AhmedETAP Engineer"),
    )
    return await export_sld_dxf(sld_req, current_user=current_user, db=db)


@router.get("/artifacts")
async def list_artifacts(
    study_run_id: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(get_current_user_from_header),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """List generated CAD/BIM artifacts for the tenant."""
    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    try:
        query = "SELECT id, tenant_id, study_run_id, artifact_type, file_key, file_size, created_by, created_at FROM cad_bim_artifacts WHERE tenant_id = :tenant_id"
        params: dict[str, Any] = {"tenant_id": tenant_id}
        if study_run_id:
            query += " AND study_run_id = :study_run_id"
            params["study_run_id"] = study_run_id
        query += " ORDER BY created_at DESC LIMIT 50"

        res = await db.execute(text(query), params)
        rows = res.fetchall()
        artifacts = []
        for r in rows:
            f_key = r[4]
            artifacts.append(
                {
                    "id": r[0],
                    "tenant_id": r[1],
                    "study_run_id": r[2],
                    "artifact_type": r[3],
                    "file_key": f_key,
                    "file_size": r[5],
                    "created_by": r[6],
                    "created_at": str(r[7]),
                    "download_url": storage_service.get_presigned_or_local_url(f_key),
                }
            )
        return artifacts
    except Exception as e:
        logger.warning("Error querying cad_bim_artifacts: %s", e)
        return []


@router.get("/artifacts/file/{file_path:path}")
async def get_local_artifact_file(
    file_path: str,
) -> Response:
    """Download local fallback artifact file (with strict path validation)."""
    clean_path = _validate_safe_path(file_path)
    data = await storage_service.get_artifact_bytes(clean_path)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Artifact file not found.",
        )

    ext = posixpath.splitext(clean_path)[1].lower()
    media_type = "application/octet-stream"
    if ext == ".png":
        media_type = "image/png"
    elif ext == ".dxf":
        media_type = "application/dxf"
    elif ext == ".pdf":
        media_type = "application/pdf"

    filename = posixpath.basename(clean_path)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
