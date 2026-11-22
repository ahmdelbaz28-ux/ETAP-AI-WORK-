"""api/pilot_entitlements.py — Administrative API endpoints for Pilot Entitlement Grants.

Strictly restricted to verified administrators:
- POST /api/v1/pilot-grants (Issue a new capability-scoped Pilot grant)
- GET /api/v1/pilot-grants (List grants)
- DELETE /api/v1/pilot-grants/{grant_id} (Revoke a grant)
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from api.dependencies import CurrentUser, get_current_user_from_header, require_role
from services.pilot_entitlements import get_pilot_store

logger = logging.getLogger("pilot_entitlements_api")

router = APIRouter(prefix="/api/v1/pilot-grants", tags=["pilot-grants"])


class PilotGrantCreateRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=128, description="Target user identifier")
    tenant_id: str = Field(..., min_length=1, max_length=128, description="Target tenant identifier")
    capability_id: str = Field(..., min_length=1, max_length=64, description="Canonical capability identifier")
    expires_at: datetime = Field(..., description="Mandatory UTC expiration timestamp")
    approval_ref: Optional[str] = Field(None, max_length=256, description="Maker-checker or change request approval reference")
    audit_metadata: Optional[Dict[str, Any]] = Field(None, description="Optional audit metadata")


class PilotGrantResponse(BaseModel):
    grant_id: str
    user_id: str
    tenant_id: str
    capability_id: str
    granted_by: str
    created_at: Optional[str]
    expires_at: Optional[str]
    revoked_at: Optional[str]
    approval_ref: Optional[str]
    audit_metadata: Optional[Dict[str, Any]]


@router.post(
    "",
    response_model=PilotGrantResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Issue a server-side Pilot execution grant (admin only)",
)
async def issue_pilot_grant(
    body: PilotGrantCreateRequest,
    current_admin: CurrentUser = Depends(require_role("admin")),
) -> Any:
    """Issue a new capability-scoped Pilot execution grant with mandatory expiration."""
    store = get_pilot_store()
    try:
        grant = store.issue_grant(
            admin_user=current_admin,
            user_id=body.user_id,
            tenant_id=body.tenant_id,
            capability_id=body.capability_id,
            expires_at=body.expires_at,
            approval_ref=body.approval_ref,
            audit_metadata=body.audit_metadata,
        )
        return grant.to_dict()
    except (ValueError, PermissionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST if isinstance(exc, ValueError) else status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except RuntimeError as r_err:
        err_msg = str(r_err)
        if "PILOT_GRANT_STORE_UNAVAILABLE" in err_msg or "PILOT_GRANT_PERSISTENCE_FAILED" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=err_msg,
            ) from r_err
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to issue pilot grant: {r_err}",
        ) from r_err
    except Exception as exc:
        logger.exception("Failed to issue pilot grant: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to issue pilot grant: {exc}",
        ) from exc


@router.get(
    "",
    response_model=List[PilotGrantResponse],
    summary="List Pilot execution grants",
)
async def list_pilot_grants(
    tenant_id: Optional[str] = Query(None, description="Filter by tenant ID"),
    user_id: Optional[str] = Query(None, description="Filter by user ID"),
    capability_id: Optional[str] = Query(None, description="Filter by capability ID"),
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> Any:
    """List Pilot execution grants. Non-admins are restricted to their own tenant/user."""
    store = get_pilot_store()
    effective_tenant = tenant_id
    effective_user = user_id

    # Tenant scoping: non-admins can only see their own tenant and user
    if current_user.role != "admin":
        effective_tenant = current_user.tenant_id
        effective_user = current_user.user_id

    try:
        grants = store.list_grants(
            tenant_id=effective_tenant,
            user_id=effective_user,
            capability_id=capability_id,
        )
        return [g.to_dict() for g in grants]
    except RuntimeError as r_err:
        err_msg = str(r_err)
        if "PILOT_GRANT_STORE_UNAVAILABLE" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=err_msg,
            ) from r_err
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list pilot grants: {r_err}",
        ) from r_err
    except Exception as exc:
        logger.exception("Failed to list pilot grants: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list pilot grants: {exc}",
        ) from exc


@router.delete(
    "/{grant_id}",
    status_code=status.HTTP_200_OK,
    summary="Revoke a Pilot execution grant (admin only)",
)
async def revoke_pilot_grant(
    grant_id: str,
    reason: str = Query("", description="Reason for revocation"),
    current_admin: CurrentUser = Depends(require_role("admin")),
) -> Any:
    """Revoke an existing server-side Pilot execution grant immediately."""
    store = get_pilot_store()
    try:
        revoked = store.revoke_grant(
            admin_user=current_admin,
            grant_id=grant_id,
            reason=reason,
        )
        if not revoked:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Pilot grant '{grant_id}' not found or already revoked",
            )
        return {"revoked": True, "grant_id": grant_id}
    except (ValueError, PermissionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN if isinstance(exc, PermissionError) else status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
