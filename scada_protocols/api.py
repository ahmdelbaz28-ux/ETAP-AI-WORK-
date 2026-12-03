"""
scada_protocols.api
===================
FastAPI router exposing SCADA protocol management endpoints.

Mount into the host FastAPI app::

    from scada_protocols.api import build_router, set_manager
    from scada_protocols.manager import SCADAProtocolManager

    manager = SCADAProtocolManager(config_path="scada_protocols/config/scada.yaml")
    manager.start()
    set_manager(manager)
    app.include_router(build_router(), prefix="/api/v1/scada/protocols")
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException

from scada_protocols.common.base import ProtocolType, probe_all

logger = logging.getLogger(__name__)

# Module-level singleton — set via ``set_manager``.
_manager_lock = threading.RLock()
_manager_singleton: Any = None
_NO_MANAGER_MSG = "No manager registered"


def set_manager(manager: Any) -> None:
    """Register the global SCADAProtocolManager used by the router."""
    global _manager_singleton
    with _manager_lock:
        _manager_singleton = manager


def get_manager() -> Any:
    with _manager_lock:
        return _manager_singleton


def _require_registered_manager() -> Any:
    """Return active SCADAProtocolManager or raise HTTP 503."""
    mgr = get_manager()
    if mgr is None:
        raise HTTPException(status_code=503, detail=_NO_MANAGER_MSG)
    return mgr


def _parse_protocol_type(protocol: str, *, include_allowed: bool = False) -> ProtocolType:
    """Parse protocol slug into ProtocolType or raise HTTP 400."""
    try:
        return ProtocolType(protocol)
    except ValueError:
        detail = f"Unknown protocol {protocol!r}"
        if include_allowed:
            detail = f"{detail}; expected one of {[p.value for p in ProtocolType]}"
        raise HTTPException(status_code=400, detail=detail) from None


def _get_configured_adapter(protocol: str) -> Any:
    """Return adapter instance for a protocol slug or raise 503/400/404."""
    mgr = _require_registered_manager()
    ptype = _parse_protocol_type(protocol)
    adapter = mgr.get_adapter(ptype)
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"{protocol} adapter not configured")
    return adapter


_PROTO_CONTROL_RESPONSES: Dict[int, Dict[str, str]] = {
    400: {"description": "Bad request — unknown SCADA protocol"},
    404: {"description": "Not found — protocol adapter not configured"},
    503: {"description": "Service unavailable — no SCADA protocol manager registered"},
}


def _register_manager_routes(router: APIRouter, require_admin: Any) -> None:
    """Register top-level SCADA protocol manager endpoints on router."""
    from fastapi import Depends

    @router.get("/libraries")
    def list_libraries() -> Dict[str, Any]:
        """Report which SCADA protocol libraries are importable in this runtime."""
        return probe_all()

    @router.get("/status")
    def get_status() -> Dict[str, Any]:
        mgr = get_manager()
        if mgr is None:
            return {
                "started": False,
                "manager_registered": False,
                "libraries": probe_all(),
            }
        result = mgr.status()
        result["manager_registered"] = True
        return result

    @router.get("/adapters")
    def list_adapters() -> List[Dict[str, Any]]:
        mgr = get_manager()
        return mgr.list_adapters() if mgr is not None else []

    @router.post(
        "/start",
        dependencies=[Depends(require_admin)],
        responses={503: {"description": "Service unavailable — no SCADA protocol manager registered"}},
    )
    def start_manager() -> Dict[str, Any]:
        mgr = _require_registered_manager()
        mgr.start()
        return {"ok": True, "started": mgr.is_started()}

    @router.post(
        "/stop",
        dependencies=[Depends(require_admin)],
        responses={503: {"description": "Service unavailable — no SCADA protocol manager registered"}},
    )
    def stop_manager() -> Dict[str, Any]:
        mgr = _require_registered_manager()
        mgr.stop()
        return {"ok": True, "started": mgr.is_started()}


def _register_protocol_routes(router: APIRouter, require_admin: Any) -> None:
    """Register per-protocol status and control endpoints on router."""
    from fastapi import Depends

    @router.get(
        "/{protocol}/status",
        responses={
            400: {"description": "Bad request — unknown SCADA protocol"},
            503: {"description": "Service unavailable — no SCADA protocol manager registered"},
        },
    )
    def protocol_status(protocol: str) -> Dict[str, Any]:
        mgr = _require_registered_manager()
        ptype = _parse_protocol_type(protocol, include_allowed=True)
        adapter = mgr.get_adapter(ptype)
        if adapter is None:
            return {"protocol": ptype.value, "configured": False}
        return {
            "protocol": ptype.value,
            "configured": True,
            "describe": adapter.describe(),
            "metric": adapter.metric.to_dict(),
            "health": adapter.health_check(),
        }

    @router.post(
        "/{protocol}/start",
        dependencies=[Depends(require_admin)],
        responses={
            **_PROTO_CONTROL_RESPONSES,
            500: {"description": "Internal server error — failed to start adapter"},
        },
    )
    def start_protocol(protocol: str) -> Dict[str, Any]:
        adapter = _get_configured_adapter(protocol)
        try:
            adapter.start()
            return {"ok": True, "state": adapter.state.value}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post(
        "/{protocol}/stop",
        dependencies=[Depends(require_admin)],
        responses=_PROTO_CONTROL_RESPONSES,
    )
    def stop_protocol(protocol: str) -> Dict[str, Any]:
        adapter = _get_configured_adapter(protocol)
        adapter.stop()
        return {"ok": True, "state": adapter.state.value}


def build_router() -> APIRouter:
    """Build a fresh APIRouter. Call once per FastAPI app."""
    from fastapi import Depends

    from api.dependencies import get_api_key, get_current_user_from_header

    # ARCHITECTURAL DESIGN NOTE (CRITICAL-1 Fix):
    # _require_admin explicitly depends on get_current_user_from_header (requiring
    # an Authorization: Bearer <jwt> token) rather than get_optional_current_user_from_header.
    # While read-only endpoints in this router (/libraries, /status, /{protocol}/status)
    # accept service-to-service calls authenticated solely via X-API-Key, mutating physical
    # SCADA control operations (/start, /stop, /{protocol}/start, /{protocol}/stop) MUST NOT
    # execute under automated/machine API keys alone. Starting and stopping operational
    # OT protocols can disrupt substation telemetry and grid switching; therefore, physical
    # SCADA control requires human administrator authentication and explicit user attribution.
    def _require_admin(
        user: Any = Depends(get_current_user_from_header),
    ) -> None:
        if getattr(user, "role", "") != "admin":
            raise HTTPException(
                status_code=403,
                detail="Admin role required for SCADA protocol control operations",
            )

    router = APIRouter(
        tags=["scada-protocols"],
        dependencies=[Depends(get_api_key)],
    )
    _register_manager_routes(router, _require_admin)
    _register_protocol_routes(router, _require_admin)
    return router


__all__ = ["build_router", "set_manager", "get_manager"]
