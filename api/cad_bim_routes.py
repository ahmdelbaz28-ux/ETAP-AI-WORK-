"""api/cad_bim_routes.py — REST API and WebSocket endpoints for CAD and BIM engine.

Provides endpoints for generating AutoCAD Single-Line Diagrams (DXF),
rendering server-side PNG previews, downloading artifacts, managing desktop pairing tokens,
outbound WebSocket transport gateway, and IEC 60364-5-52 conduit sizing.
Protected by strict RBAC, path traversal guards, and audit logging.
"""

from __future__ import annotations

import logging
import os
import posixpath
import uuid
from typing import Any, Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.database import get_db
from api.dependencies import CurrentUser, get_current_user_from_header, require_role
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.autocad.server_preview_renderer import ServerPreviewRenderer
from cad_bim.autocad.sld_translator import SldTranslator
from cad_bim.cad_models import (
    ApprovalRecord,
    BimSyncPayload,
    ConduitSizingRequest,
    ConduitSizingResult,
    DesktopCommandEnvelope,
    DesktopCommandResponse,
    GeneratePairingTokenRequest,
    PairingTokenInfo,
    SLDExportRequest,
)
from cad_bim.revit.bim_sync_service import bim_sync_service
from cad_bim.revit.conduit_sizer_iec import ConduitSizerIEC
from cad_bim.storage_service import CadStorageService, storage_service
from cad_bim.transport.pairing_manager import pairing_manager
from cad_bim.transport.wss_gateway import wss_gateway

logger = logging.getLogger(__name__)


def _log_safe(value: object) -> str:
    """S5145 hardening: neutralize control characters (CR/LF and other C0) in
    user-derived values before they reach log sinks, to prevent log injection."""
    return str(value).translate(dict.fromkeys(range(32), " "))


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


# ============================================================================
# Phase 1: DXF & Preview Export Endpoints
# ============================================================================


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

    # SECURITY (audit 2026-12 HIGH): study_run_id joins file keys — reject
    # traversal payloads at the boundary (chokepoint also enforced in
    # CadStorageService.save_artifact).
    try:
        CadStorageService.sanitize_study_run_id(request.study_run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_STUDY_RUN_ID", "message": str(exc)},
        ) from exc

    try:
        # 1. Generate DXF drawing + reconciliation metadata
        gen = DxfCloudGenerator(dxf_version=request.dxf_version)
        dxf_bytes, dxf_meta = gen.generate_sld_dxf_with_metadata(request)

        # 2. Render server-side PNG preview
        preview_png_bytes = ServerPreviewRenderer.render_dxf_to_png(dxf_bytes)

        # 3. Persist artifacts + reconciliation report to R2 / durable storage
        import json as _json

        dxf_filename = f"sld_{request.study_run_id}.dxf"
        png_filename = f"preview_{request.study_run_id}.png"
        recon_filename = f"reconciliation_{request.study_run_id}.json"

        dxf_key, dxf_url = await storage_service.save_artifact(
            tenant_id, request.study_run_id, dxf_filename, dxf_bytes, "application/dxf"
        )
        png_key, png_url = await storage_service.save_artifact(
            tenant_id, request.study_run_id, png_filename, preview_png_bytes, "image/png"
        )
        recon_bytes = _json.dumps(dxf_meta["reconciliation"], indent=2).encode("utf-8")
        recon_key, recon_url = await storage_service.save_artifact(
            tenant_id, request.study_run_id, recon_filename, recon_bytes, "application/json"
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
                    "metadata_json": _json.dumps(dxf_meta),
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
            "reconciliation_url": recon_url,
            "reconciliation_key": recon_key,
            "file_size": len(dxf_bytes),
            "preview_size": len(preview_png_bytes),
            "layers": list(DxfCloudGenerator.LAYERS.keys()),
            "entity_count": dxf_meta["entity_count"],
            "feeder_id_rendered": dxf_meta["feeder_id_rendered"],
            "reconciliation": dxf_meta["reconciliation"],
            "is_empty_study": dxf_meta["is_empty_study"],
            "data_gaps": dxf_meta["data_gaps"],
            "assumptions": dxf_meta["assumptions"],
            "verification_stamp": dxf_meta["verification_stamp"],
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
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
) -> Response:
    """Download local fallback artifact file (with strict path validation).

    SECURITY (audit 2026-12 HIGH — cross-tenant artifact IDOR): this route
    used to be unauthenticated and unscoped — any caller who knew or guessed
    a file key could read another tenant's artifacts. It now requires an
    authenticated engineering role AND the key must live inside the caller's
    own tenant namespace (``artifacts/{tenant}/...``).
    """
    clean_path = _validate_safe_path(file_path)

    caller_tenant = str(getattr(current_user, "tenant_id", "") or "").strip()
    parts = [p for p in clean_path.split("/") if p]
    if len(parts) < 2 or parts[0] != "artifacts":
        # Unknown key namespace — do not disclose anything.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Artifact file not found.",
        )
    if not caller_tenant or parts[1] != caller_tenant:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "CROSS_TENANT_FORBIDDEN",
                "message": "Artifact belongs to another tenant.",
            },
        )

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


@router.post("/artifacts/purge-expired")
async def purge_expired_artifacts_endpoint(
    days: int = Query(30, ge=1, le=365, description="Retention threshold in days"),
    current_user: CurrentUser = Depends(require_role("admin")),
) -> dict[str, Any]:
    """Purge expired artifact BLOBs older than specified days (Admin only, Gate A)."""
    count = await storage_service.purge_expired_artifacts(days=days)
    return {"success": True, "purged_count": count, "retention_days": days}


# ============================================================================
# Phase 2: Desktop Pairing, WSS Channel & Dispatch Endpoints
# ============================================================================


@router.post("/pairing/generate", response_model=PairingTokenInfo)
async def generate_pairing_token(
    payload: GeneratePairingTokenRequest,
    current_user: CurrentUser = Depends(require_role("admin", "lead_engineer")),
) -> PairingTokenInfo:
    """Generate a cryptographic pairing token for desktop bridges (Admin only)."""
    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    user_id = getattr(current_user, "user_id", "system")

    token_info = pairing_manager.generate_token(
        tenant_id=tenant_id,
        user_id=user_id,
        client_software=payload.client_software,
        ttl_hours=payload.ttl_hours,
    )
    return token_info


@router.get("/pairing/status", response_model=list[PairingTokenInfo])
async def get_pairing_tokens(
    current_user: CurrentUser = Depends(require_role("admin", "lead_engineer", "engineer")),
) -> list[PairingTokenInfo]:
    """List pairing tokens for the current tenant."""
    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    return pairing_manager.list_tokens(tenant_id)


@router.post("/pairing/revoke")
async def revoke_pairing_token(
    token: str = Query(..., description="Token to revoke"),
    current_user: CurrentUser = Depends(require_role("admin")),
) -> dict[str, Any]:
    """Revoke an active pairing token (Admin only)."""
    user_id = getattr(current_user, "user_id", "system")
    success = pairing_manager.revoke_token(token, user_id=user_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Token not found or already revoked.",
        )
    return {"success": True, "token": token, "status": "revoked"}


@router.get("/desktop/connected-agents")
async def list_connected_desktop_agents(
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
) -> list[dict[str, Any]]:
    """List currently connected AutoCAD and Revit desktop agents."""
    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    return wss_gateway.get_connected_clients(tenant_id)


# Gate T3 / T-A3: In-memory single-process dual-control approval store for desktop bridge commands.
# OPERATIONAL LIMIT (F-16.4): Single-process only — multi-worker production deployments require a
# shared persistent store (Redis / PostgreSQL) so consume-once state is atomic across workers.
import threading as _threading

_DESKTOP_APPROVALS: dict[str, ApprovalRecord] = {}
_APPROVAL_LOCK = _threading.Lock()


def register_desktop_approval(
    *,
    issued_by: str,
    issued_by_role: str,
    approved_for_tenant: str,
    action: str,
    payload: dict[str, Any],
    ttl_minutes: int = 15,
) -> ApprovalRecord:
    """Issue a bounded (<= 15 min) ApprovalRecord bound to action, tenant, and payload SHA-256."""
    import datetime

    from cad_bim.truth.integrity_gate import compute_sha256

    if issued_by_role not in ("admin", "lead_engineer"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="APPROVAL_ROLE_FORBIDDEN: Only admin or lead_engineer can issue desktop approvals.",
        )
    bounded_ttl = min(max(1, ttl_minutes), 15)
    now = datetime.datetime.now(datetime.timezone.utc)
    expires = now + datetime.timedelta(minutes=bounded_ttl)
    rec = ApprovalRecord(
        id=f"apr_{uuid.uuid4().hex[:12]}",
        issued_by=issued_by,
        issued_by_role=issued_by_role,
        approved_for_tenant=approved_for_tenant,
        action=action,
        created_at=now.isoformat(),
        expires_at=expires.isoformat(),
        payload_sha256=compute_sha256(payload),
    )
    _DESKTOP_APPROVALS[rec.id] = rec
    logger.info(
        "DESKTOP_APPROVAL_ISSUED id=%s action=%s tenant=%s by=%s role=%s",
        rec.id,
        _log_safe(action),
        _log_safe(approved_for_tenant),
        _log_safe(issued_by),
        _log_safe(issued_by_role),
    )
    return rec


def validate_and_consume_desktop_approval(
    approval_id: Optional[str],
    *,
    tenant_id: str,
    action: str,
    payload: dict[str, Any],
    executor_user_id: Optional[str] = None,
) -> ApprovalRecord:
    """Atomically validate AND reserve/consume an ApprovalRecord in one critical section (Gate T-A2).

    Prevents TOCTOU concurrent replay by setting ``consumed_at`` under ``_APPROVAL_LOCK``
    before dispatch. If dispatch fails (``CommandContractError`` / ``ConnectionError`` /
    ``TimeoutError``), callers MUST invoke ``release_desktop_approval(approval_id)`` so
    legitimate retries remain possible.
    """
    import datetime

    from cad_bim.truth.integrity_gate import compute_sha256

    with _APPROVAL_LOCK:
        if not approval_id or approval_id not in _DESKTOP_APPROVALS:
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=MISSING_OR_UNKNOWN action=%s tenant=%s", action, tenant_id)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_REQUIRED: Valid ApprovalRecord required.")

        rec = _DESKTOP_APPROVALS[approval_id]
        if rec.consumed_at is not None:
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=APPROVAL_ALREADY_USED id=%s action=%s", approval_id, action)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_ALREADY_USED")

        if rec.approved_for_tenant != tenant_id or rec.action != action:
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=SCOPE_MISMATCH id=%s action=%s", approval_id, action)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_SCOPE_MISMATCH")

        now = datetime.datetime.now(datetime.timezone.utc)
        if now >= datetime.datetime.fromisoformat(rec.expires_at):
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=EXPIRED id=%s action=%s", approval_id, action)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_EXPIRED")

        if rec.payload_sha256 != compute_sha256(payload):
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=PAYLOAD_HASH_MISMATCH id=%s", approval_id)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_PAYLOAD_MISMATCH")

        if executor_user_id and rec.issued_by == executor_user_id:
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=MAKER_CHECKER_VIOLATION id=%s user=%s", approval_id, executor_user_id)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="MAKER_CHECKER_VIOLATION: Approver cannot execute own approval.")

        consumed_rec = rec.model_copy(update={"consumed_at": now.isoformat()})
        _DESKTOP_APPROVALS[approval_id] = consumed_rec
        logger.info("DESKTOP_APPROVAL_RESERVED id=%s action=%s tenant=%s", approval_id, action, tenant_id)
        return consumed_rec


def release_desktop_approval(approval_id: Optional[str]) -> None:
    """Release an atomic approval reservation when dispatch fails before completion."""
    if not approval_id:
        return
    with _APPROVAL_LOCK:
        rec = _DESKTOP_APPROVALS.get(approval_id)
        if rec is not None and rec.consumed_at is not None:
            _DESKTOP_APPROVALS[approval_id] = rec.model_copy(update={"consumed_at": None})
            logger.info("DESKTOP_APPROVAL_RELEASED id=%s", approval_id)


async def _validate_and_consume_desktop_approval_async(
    approval_id: Optional[str],
    *,
    tenant_id: str,
    action: str,
    payload: dict[str, Any],
    executor_user_id: Optional[str] = None,
) -> ApprovalRecord:
    """Multi-worker async ApprovalRecord validation + atomic consume-once via Redis when REDIS_URL is set."""
    if not os.getenv("REDIS_URL", "").strip():
        return validate_and_consume_desktop_approval(
            approval_id,
            tenant_id=tenant_id,
            action=action,
            payload=payload,
            executor_user_id=executor_user_id,
        )

    import datetime

    from cad_bim.transport.pairing_manager import get_approval_store
    from cad_bim.truth.integrity_gate import compute_sha256

    if not approval_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_REQUIRED: Valid ApprovalRecord required.")

    store = get_approval_store()
    try:
        raw = await store.get(approval_id)
        if raw is None:
            # Fallback for unit tests that populated _DESKTOP_APPROVALS synchronously without REDIS_URL
            if approval_id in _DESKTOP_APPROVALS:
                return validate_and_consume_desktop_approval(
                    approval_id,
                    tenant_id=tenant_id,
                    action=action,
                    payload=payload,
                    executor_user_id=executor_user_id,
                )
            logger.warning("DESKTOP_APPROVAL_REJECTED reason=MISSING_OR_ALREADY_USED id=%s action=%s", approval_id, action)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_REQUIRED: Valid ApprovalRecord required.")

        rec = ApprovalRecord(**raw)
        if rec.consumed_at is not None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_ALREADY_USED")
        if rec.approved_for_tenant != tenant_id or rec.action != action:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_SCOPE_MISMATCH")
        now = datetime.datetime.now(datetime.timezone.utc)
        if now >= datetime.datetime.fromisoformat(rec.expires_at):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_EXPIRED")
        if rec.payload_sha256 != compute_sha256(payload):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_PAYLOAD_MISMATCH")
        if executor_user_id and rec.issued_by == executor_user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="MAKER_CHECKER_VIOLATION: Approver cannot execute own approval.")

        consumed = await store.atomic_consume(approval_id, consumer_id=executor_user_id or "system")
        if consumed is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="APPROVAL_ALREADY_USED")

        consumed_rec = rec.model_copy(update={"consumed_at": consumed.get("consumed_at", now.isoformat())})
        with _APPROVAL_LOCK:
            if approval_id in _DESKTOP_APPROVALS:
                _DESKTOP_APPROVALS[approval_id] = consumed_rec
        return consumed_rec
    finally:
        close_fn = getattr(store, "close", None)
        if callable(close_fn):
            await close_fn()


async def _release_desktop_approval_async(rec: Optional[ApprovalRecord]) -> None:
    """Release an atomic approval reservation back to in-memory/Redis store on pre-exec failure."""
    if rec is None:
        return
    release_desktop_approval(rec.id)
    if not os.getenv("REDIS_URL", "").strip():
        return

    import datetime

    from cad_bim.transport.pairing_manager import get_approval_store

    remaining = int((datetime.datetime.fromisoformat(rec.expires_at) - datetime.datetime.now(datetime.timezone.utc)).total_seconds())
    if remaining <= 0:
        return
    store = get_approval_store()
    try:
        restored = rec.model_copy(update={"consumed_at": None})
        await store.atomic_create(rec.id, restored.model_dump(), ttl_sec=remaining)
    finally:
        close_fn = getattr(store, "close", None)
        if callable(close_fn):
            await close_fn()


# Backward-compat aliases for existing callers/tests
validate_desktop_approval = validate_and_consume_desktop_approval


def consume_desktop_approval(approval_id: str) -> None:
    """No-op compatibility helper; reservation is now atomic inside validate_and_consume_desktop_approval."""
    _ = approval_id


def derive_server_source_kind(current_user: Any, client_claimed_source: Optional[str] = None) -> str:
    """Derive source_kind strictly from server auth context (Gate T-A3.2).

    Never trusts client-supplied ``source_kind="user"`` if the authenticated session
    is an agent/planner. Also preserves ``"planner"`` if client explicitly declares
    planner origin so ``expose_to_planner=false`` still fails closed.
    """
    role = str(getattr(current_user, "role", "") or "").lower()
    auth_type = str(getattr(current_user, "auth_type", "") or "").lower()
    is_agent = bool(getattr(current_user, "is_agent", False))
    if is_agent or role in ("planner", "agent") or auth_type in ("planner", "agent"):
        return "planner"
    if (client_claimed_source or "").lower() in ("planner", "agent"):
        return "planner"
    return "user"


@router.post("/desktop/approvals", response_model=ApprovalRecord)
async def create_desktop_approval(
    action: str = Query(...),
    payload: dict[str, Any] | None = None,
    ttl_minutes: int = Query(15, ge=1, le=15),
    current_user: CurrentUser = Depends(require_role("admin", "lead_engineer")),
) -> ApprovalRecord:
    """Issue a dual-control ApprovalRecord (admin / lead_engineer only, <= 15 min)."""
    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    user_id = getattr(current_user, "user_id", "unknown")
    role = getattr(current_user, "role", "admin")
    rec = register_desktop_approval(
        issued_by=user_id,
        issued_by_role=role,
        approved_for_tenant=tenant_id,
        action=action,
        payload=payload or {},
        ttl_minutes=ttl_minutes,
    )
    if os.getenv("REDIS_URL", "").strip():
        from cad_bim.transport.pairing_manager import get_approval_store

        store = get_approval_store()
        try:
            bounded_ttl = min(max(1, ttl_minutes), 15) * 60
            await store.atomic_create(rec.id, rec.model_dump(), ttl_sec=bounded_ttl)
        finally:
            close_fn = getattr(store, "close", None)
            if callable(close_fn):
                await close_fn()
    return rec


@router.post("/desktop/dispatch-command", response_model=DesktopCommandResponse)
async def dispatch_desktop_command(
    envelope: DesktopCommandEnvelope,
    target_client_id: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
) -> DesktopCommandResponse:
    """Send live command envelope to connected desktop client."""
    from cad_bim.contracts.command_registry import CommandContractError, load_command_registry

    tenant_id = getattr(current_user, "tenant_id", "default_tenant")
    user_id = getattr(current_user, "user_id", None)
    # Gate T-A3.2: server-derive source_kind from auth context before contract check
    server_source_kind = derive_server_source_kind(current_user, envelope.source_kind)
    envelope = envelope.model_copy(update={"source_kind": server_source_kind})

    try:
        reg = load_command_registry()
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"REGISTRY_UNAVAILABLE: {exc}") from exc

    spec = reg.get("commands", {}).get(envelope.action)
    if spec and envelope.source_kind in ("planner", "agent") and not spec.get("expose_to_planner", False):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"PLANNER_FORBIDDEN: Action '{envelope.action}' cannot be invoked by planner/agent.")

    has_valid_approval = False
    reserved_rec: Optional[ApprovalRecord] = None
    if spec and spec.get("requires_approval", False):
        reserved_rec = await _validate_and_consume_desktop_approval_async(
            envelope.approval_id,
            tenant_id=tenant_id,
            action=envelope.action,
            payload=envelope.payload,
            executor_user_id=user_id,
        )
        has_valid_approval = True

    try:
        response = await wss_gateway.dispatch_command(
            tenant_id=tenant_id,
            envelope=envelope,
            target_client_id=target_client_id,
            timeout_seconds=20.0,
            has_valid_approval=has_valid_approval,
        )
        return response
    except CommandContractError as cce:
        if has_valid_approval:
            await _release_desktop_approval_async(reserved_rec)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(cce)) from cce
    except ConnectionError as ce:
        if has_valid_approval:
            await _release_desktop_approval_async(reserved_rec)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Desktop agent offline: {str(ce)}. Please use the Cloud DXF export fallback.",
        ) from ce
    except TimeoutError as te:
        if has_valid_approval:
            await _release_desktop_approval_async(reserved_rec)
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=f"Desktop agent response timeout: {str(te)}",
        ) from te


# ============================================================================
# Phase 2: Conduit Sizing (IEC 60364-5-52) & BIM Sync Endpoints
# ============================================================================


@router.post("/sizing/conduit", response_model=ConduitSizingResult)
async def size_conduit(
    request: ConduitSizingRequest,
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
) -> ConduitSizingResult:
    """Calculate cable cross-sectional area and recommend conduit size per IEC 60364-5-52."""
    try:
        return ConduitSizerIEC.size_conduit(request)
    except Exception as e:
        logger.exception("Conduit sizing error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Conduit sizing calculation failed: {str(e)}",
        ) from e


@router.post("/bim/sync-payload/{study_run_id}", response_model=BimSyncPayload)
async def generate_bim_payload(
    study_run_id: str,
    payload: ExportFromStudyPayload,
    standard: str = Query("IEC", description="IEC or NEC"),
    acknowledge_stale: bool = Query(False, description="Explicitly acknowledge stale/incomplete study data"),
    current_user: CurrentUser = Depends(require_role("engineer", "admin", "lead_engineer", "checker")),
) -> BimSyncPayload:
    """Construct 3D BIM payload from study dictionary with automated conduit sizing."""
    from cad_bim.autocad.sld_translator import STAMP_VERIFIED

    try:
        bim_payload = bim_sync_service.translate_study_to_bim(
            study_run_id=study_run_id,
            study_data=payload.study_data,
            project_name=payload.project_name,
            standard=standard,
        )
    except Exception as e:
        logger.exception("BIM payload generation error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"BIM synchronization payload generation failed: {str(e)}",
        ) from e

    if bim_payload.verification_stamp != STAMP_VERIFIED:
        if not acknowledge_stale:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "STALE_STUDY_REQUIRES_RECOMPUTATION",
                    "verification_stamp": bim_payload.verification_stamp,
                    "data_gaps": bim_payload.data_gaps,
                    "invalidated_reasons": bim_payload.metadata.get("invalidated_reasons", []),
                },
            )
        logger.warning(
            "STALE_STUDY_ACKNOWLEDGED study_run_id=%s user=%s stamp=%s",
            _log_safe(study_run_id),
            _log_safe(getattr(current_user, "user_id", None)),
            _log_safe(bim_payload.verification_stamp),
        )

    return bim_payload


# ============================================================================
# Phase 2: Outbound WebSocket Channel
# ============================================================================


@router.websocket("/agent-channel")
async def desktop_agent_websocket(
    websocket: WebSocket,
    software: str = Query("AutoCAD", description="Target software: AutoCAD or Revit"),
) -> None:
    """Outbound WebSocket endpoint connecting desktop add-ins to AhmedETAP platform.

    Gate N2.1: Authenticates X-Pairing-Token / Sec-WebSocket-Protocol header
    BEFORE websocket.accept(), rejecting query-string tokens fail-closed (4401).
    """
    token, reject_reason = wss_gateway.extract_token_before_accept(websocket)
    if reject_reason or not token:
        logger.warning(
            "Rejecting unauthorized WebSocket handshake before accept (software=%s reason=%s)",
            _log_safe(software),
            _log_safe(reject_reason),
        )
        await websocket.close(code=4401, reason=reject_reason or "Unauthorized")
        return

    client_id = f"{software.lower()}_{uuid.uuid4().hex[:8]}"
    remote_ip = websocket.client.host if websocket.client else None

    # Authenticate token in constant time BEFORE accept()
    conn = await wss_gateway.register(
        websocket=websocket,
        token_str=token,
        client_id=client_id,
        remote_ip=remote_ip,
    )

    if not conn:
        logger.warning("Rejecting unauthorized WebSocket handshake for software=%s", _log_safe(software))
        await websocket.close(code=4401, reason="Unauthorized or expired pairing token")
        return

    await websocket.accept()

    # Notify connected client
    await websocket.send_text(
        f'{{"action":"welcome","client_id":"{client_id}","software":"{conn.software}","tenant_id":"{conn.tenant_id}"}}'
    )

    try:
        while True:
            text_data = await websocket.receive_text()
            response = await wss_gateway.handle_message(client_id, text_data)
            if response:
                await websocket.send_text(response)
    except WebSocketDisconnect:
        logger.info("Desktop agent disconnected: %s", _log_safe(client_id))
    except Exception as e:
        logger.warning("WebSocket exception for %s: %s", _log_safe(client_id), _log_safe(e))
    finally:
        await wss_gateway.unregister(client_id)
