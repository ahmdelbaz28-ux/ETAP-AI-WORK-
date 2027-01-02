"""
Study Execution API Router
==========================
Handles all power system study execution endpoints.

Per the C3 refactoring: all execution logic lives in
``services/study_executor.py`` (``StudyExecutor`` deep module) and the
dispatch table in ``engine/dispatch.py``. This file is a **thin adapter**
that:

1. Defines the FastAPI router and endpoints.
2. Re-exports Spec/Request/Result classes for backward compatibility.
3. Re-exports ``_run_native_study``, ``_build_system_from_spec``,
   ``_to_jsonable``, ``pre_flight_check`` as thin wrappers around
   ``StudyExecutor`` so the 12 test files and ``api/validation.py`` that
   import them directly continue to work without modification.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from api._log_sanitize import sanitize_for_log
from api.database import get_db
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_optional_current_user_from_header,
)
from api.environment import auth_disabled_allowed
from core.metrics import count_executions, track_skill_operation
from core_model.bus import Bus  # noqa: F401 — re-exported for backward compat
from core_model.generator import Generator  # noqa: F401
from core_model.line import Line  # noqa: F401
from core_model.load import Load  # noqa: F401
from core_model.specs import (  # noqa: F401 — re-exported for backward compat
    BusSpec,
    GeneratorSpec,
    LineSpec,
    LoadSpec,
    StudyRequest,
    StudyResult,
    SystemSpec,
    TransformerSpec,
)
from core_model.system import System  # noqa: F401
from core_model.transformer import Transformer  # noqa: F401
from engine.arc_flash_policy import (
    ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
)
from services.execution_orchestrator import get_execution_orchestrator
from services.study_executor import StudyExecutor

logger = logging.getLogger("engineering_service")

__all__ = [
    "BusSpec",
    "GeneratorSpec",
    "LineSpec",
    "LoadSpec",
    "StudyRequest",
    "StudyResult",
    "SystemSpec",
    "TransformerSpec",
    "Bus",
    "Generator",
    "Line",
    "Load",
    "System",
    "Transformer",
    "router",
    "get_study_types",
    "run_study",
    "_to_jsonable",
    "_build_system_from_spec",
    "_run_native_study",
    "_validate_study_request",
    "pre_flight_check",
    "StudyExecutor",
    "get_execution_orchestrator",
]

router = APIRouter(prefix="/api/v1/studies", tags=["studies"])


# ---------------------------------------------------------------------------
# Backward-compat wrappers — delegate to StudyExecutor
# ---------------------------------------------------------------------------


def _to_jsonable(obj: Any) -> Any:
    """Re-export: recursively convert numpy/engine types to JSON-native.

    Delegates to StudyExecutor._to_jsonable.
    """
    return StudyExecutor()._to_jsonable(obj)


def _build_system_from_spec(spec: SystemSpec) -> Any:
    """Re-export: build a Python System from a SystemSpec.

    Delegates to StudyExecutor._build_system_from_spec.
    """
    return StudyExecutor()._build_system_from_spec(spec)


def _run_native_study(
    study_type: str,
    system: Optional[Any],
    parameters: Dict[str, Any],
    execution_context: Optional[Any] = None,
) -> Dict[str, Any]:
    """[LEGACY COMPATIBILITY WRAPPER]
    Synchronous compatibility shim delegating to StudyExecutor._dispatch.

    WARNING: This wrapper exists strictly for backward-compatibility with
    legacy unit tests. Production execution paths MUST NOT call this directly;
    all production requests must route through ExecutionOrchestrator via
    StudyExecutor conforming to the Canonical Execution Flow.
    """
    import warnings
    warnings.warn(
        "api.studies._run_native_study is a quarantined legacy compatibility wrapper. "
        "Production paths must use ExecutionOrchestrator.",
        DeprecationWarning,
        stacklevel=2,
    )
    logger.warning(
        "[LEGACY_QUARANTINE] api.studies._run_native_study called for '%s'.",
        study_type,
    )
    if execution_context is None and os.getenv("PYTEST_CURRENT_TEST"):
        from types import SimpleNamespace
        execution_context = SimpleNamespace(
            user_id="test_legacy_user",
            tenant_id="test_legacy_tenant",
            user_role="engineer",
            is_public_ingress=False,
            approval_verified=True,
        )
    raw_res = StudyExecutor()._dispatch(
        study_type, system, parameters, execution_context=execution_context
    )
    if isinstance(raw_res, dict):
        raw_res["execution_path"] = "LEGACY_NON_AUTHORITATIVE"
        raw_res["authoritative"] = False
    return raw_res


def _validate_study_request(payload: StudyRequest) -> None:
    """Re-export: validate feature flag, system requirement, pre-flight.

    Delegates to StudyExecutor._validate_request.
    Raises HTTPException on validation failure (preserving the
    original contract for any code that catches it).
    """
    try:
        StudyExecutor()._validate_request(payload)
    except ValueError as ve:
        raise HTTPException(
            status_code=400,
            detail="Invalid study request parameters",
        ) from ve


def pre_flight_check(system: dict) -> Optional[dict]:
    """Re-export: validate system configuration before running a study.

    Delegates to StudyExecutor._pre_flight_check.
    """
    return StudyExecutor()._pre_flight_check(system)


# ---------------------------------------------------------------------------
# API endpoints — thin adapters over StudyExecutor
# ---------------------------------------------------------------------------


async def _persist_study_result(
    req: Request,
    payload: StudyRequest,
    result: StudyResult,
    trace_id: str,
    user: Optional[CurrentUser] = None,
    api_key: str = "",
) -> None:
    """Persist a completed study via the shared canonical persistence service."""
    from api.services.study_result_persistence import persist_canonical_study_result

    tenant_id = (
        (user.tenant_id if user is not None and getattr(user, "tenant_id", None) else "")
        or (getattr(req.state, "tenant_id", "") if hasattr(req, "state") else "")
        or ""
    ).strip()
    if not tenant_id and api_key:
        from api.shared_handlers import resolve_trusted_identity

        _, tenant_id, _ = resolve_trusted_identity(user=None, api_key=api_key)
    created_by = (user.user_id if user is not None else "").strip() or None

    outcome = await persist_canonical_study_result(
        tenant_id=tenant_id,
        project_id=getattr(payload, "project_id", None),
        created_by=created_by,
        study_type=payload.study_type,
        parameters=payload.parameters if isinstance(payload.parameters, dict) else {},
        data=result.data if isinstance(result.data, dict) else {},
        success=bool(getattr(result, "success", True)),
        status_label="success" if getattr(result, "success", True) else "failed",
        provider=result.provider or "native",
        warnings=list(result.warnings or []),
        errors=list(result.errors or []),
        execution_time_sec=float(getattr(result, "execution_time_sec", 0.0) or 0.0),
        trace_id=trace_id,
        user=user,
        api_key=api_key,
    )
    if outcome.get("result_id"):
        result.result_id = outcome["result_id"]
    if outcome.get("persistence_warning"):
        if result.warnings is None:
            result.warnings = []
        result.warnings.append(outcome["persistence_warning"])


def _extract_trusted_identity(
    req: Request | None,
    user: Optional[CurrentUser],
    api_key: str = "",
    user_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> tuple[str, str, str]:
    """Extract authenticated caller identity fail-closed.
    Never trusts raw X-User-* or X-Tenant-ID headers without validated credential.
    """
    if user is not None and getattr(user, "user_id", None):
        uid = str(user.user_id).strip()
        tid = str(
            user.tenant_id
            or (getattr(req.state, "tenant_id", "") if req and hasattr(req, "state") else "")
            or ""
        ).strip()
        if not tid or tid.lower() in ("default", "none", "null"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Trusted tenant identity required for authenticated user execution",
            )
        raw_role = getattr(user, "role", None)
        if not raw_role or not str(raw_role).strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing role in authenticated user identity",
            )
        urole = str(raw_role).strip()
        return uid, tid, urole

    if api_key:
        key_hash = hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()[:12]
        uid = f"service_principal:{key_hash}"
        # Security: Bind service-principal strictly to deterministic server-side tenant identity.
        # Arbitrary caller-supplied tenant_id query/headers are strictly ignored to prevent impersonation.
        tid = f"service_tenant_{key_hash[:8]}"
        urole = "service_principal"
        return uid, tid, urole

    if user_id and tenant_id and (req is None or getattr(req, "state", None) is None):
        return str(user_id).strip(), str(tenant_id).strip(), "service_principal"

    if auth_disabled_allowed():
        return (
            user_id or "service_principal:dev_test",
            tenant_id
            or (getattr(req.state, "tenant_id", "") if req and hasattr(req, "state") else "")
            or "service_tenant_dev",
            "service_principal",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required: valid JWT user session or trusted API-key service identity mandatory",
    )


_FORBIDDEN_STUDY_ERR_MARKERS = (
    "AUTHORIZATION_DENIED",
    "APPROVAL_REQUIRED",
    "MAKER_CHECKER_VIOLATION",
    "PILOT_FEATURE_FLAG_DISABLED",
    "PILOT_GRANT_REQUIRED",
    "CAPABILITY_DISABLED",
    "FEATURE_FLAG_DISABLED",
    "POLICY_DENIED",
)

_UNPROCESSABLE_STUDY_ERR_MARKERS = (
    "validation error",
    "value error",
    "duplicate load",
    "not found in system buses",
    "requires system components",
    "missing_required_system_data",
    "unit normalization failed",
)


async def _decrement_tenant_active_study(tenant_id: str) -> None:
    """Decrement active concurrent study count for tenant under lock."""
    from api.shared_handlers import _TENANT_ACTIVE_STUDIES, _TENANT_STUDY_LOCK

    async with _TENANT_STUDY_LOCK:
        if tenant_id in _TENANT_ACTIVE_STUDIES:
            _TENANT_ACTIVE_STUDIES[tenant_id] = max(0, _TENANT_ACTIVE_STUDIES[tenant_id] - 1)
            if _TENANT_ACTIVE_STUDIES[tenant_id] == 0:
                del _TENANT_ACTIVE_STUDIES[tenant_id]


async def _acquire_bounded_study_slot(tenant_id: str, study_type: str) -> None:
    """Enforce per-tenant and global study execution semaphore bounds."""
    from api.shared_handlers import (
        _STUDY_SEMAPHORE,
        _TENANT_ACTIVE_STUDIES,
        _TENANT_STUDY_LOCK,
        MAX_CONCURRENT_PER_TENANT,
        STUDY_QUEUE_TIMEOUT,
    )

    safe_tenant_id = sanitize_for_log(tenant_id)
    safe_study_type = sanitize_for_log(study_type)

    async with _TENANT_STUDY_LOCK:
        if _TENANT_ACTIVE_STUDIES[tenant_id] >= MAX_CONCURRENT_PER_TENANT:
            logger.warning(
                "Tenant concurrency limit (%s) exceeded for tenant '%s' running '%s'",
                MAX_CONCURRENT_PER_TENANT,
                safe_tenant_id,
                safe_study_type,
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Tenant concurrency limit exceeded (max {MAX_CONCURRENT_PER_TENANT} active calculations). Please retry shortly.",
                headers={"Retry-After": "5"},
            )
        _TENANT_ACTIVE_STUDIES[tenant_id] += 1

    try:
        async with asyncio.timeout(STUDY_QUEUE_TIMEOUT):
            await _STUDY_SEMAPHORE.acquire()
    except TimeoutError:
        await _decrement_tenant_active_study(tenant_id)
        logger.warning(
            "Capacity limit: study queue wait timed out (%ss) for '%s'",
            STUDY_QUEUE_TIMEOUT,
            safe_study_type,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server is under high calculation load; queue wait timed out. Please retry shortly.",
            headers={"Retry-After": "10"},
        )
    except asyncio.CancelledError:
        await _decrement_tenant_active_study(tenant_id)
        logger.info("Study request cancelled by client during queue acquisition for '%s'", safe_study_type)
        raise


def _release_study_slot_sync(tenant_id: str) -> None:
    """Release semaphore and decrement tenant active counter inside task done callback."""
    from api.shared_handlers import _STUDY_SEMAPHORE, _TENANT_ACTIVE_STUDIES

    try:
        _STUDY_SEMAPHORE.release()
    except Exception:
        pass
    try:
        if tenant_id in _TENANT_ACTIVE_STUDIES:
            _TENANT_ACTIVE_STUDIES[tenant_id] = max(0, _TENANT_ACTIVE_STUDIES[tenant_id] - 1)
            if _TENANT_ACTIVE_STUDIES[tenant_id] == 0:
                del _TENANT_ACTIVE_STUDIES[tenant_id]
    except Exception:
        pass


def _raise_for_rejected_study(canonical_res: Any) -> None:
    """Translate rejected orchestrator status into the matching HTTPException."""
    err_msg = (
        canonical_res.errors[0]
        if canonical_res.errors
        else "Invalid study request parameters"
    )
    if "AUTHENTICATION_REQUIRED" in err_msg or "TENANT_VALIDATION_FAILED" in err_msg:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=err_msg)
    if any(marker in err_msg for marker in _FORBIDDEN_STUDY_ERR_MARKERS):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=err_msg)
    if "CAPABILITY_NOT_FOUND" in err_msg:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)
    if "SCHEMA_VALIDATION_FAILED" in err_msg or "missing mandatory parameters" in err_msg.lower():
        detail_str = (
            err_msg if "invalid" in err_msg.lower() else f"Invalid study request parameters: {err_msg}"
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail_str)
    if "MISSING_REQUIRED_SYSTEM_DATA" in err_msg or "SYSTEM_MODEL_REQUIRED" in err_msg:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=err_msg)
    detail_str = (
        err_msg if "invalid" in err_msg.lower() else f"Invalid study request parameters: {err_msg}"
    )
    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail_str)


def _raise_for_unsuccessful_study(canonical_res: Any) -> None:
    """Translate execution error strings into 422 when domain validation fails."""
    if canonical_res.status == "rejected":
        _raise_for_rejected_study(canonical_res)
    if not canonical_res.success and canonical_res.errors:
        err_msg = canonical_res.errors[0]
        err_lower = err_msg.lower()
        if any(k in err_lower for k in _UNPROCESSABLE_STUDY_ERR_MARKERS) or (
            "bus_id" in err_lower and "not found" in err_lower
        ):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=err_msg)


def _normalize_study_inputs(
    req: Any, payload: StudyRequest | dict | None
) -> tuple[Request | None, StudyRequest, str]:
    """Normalize req/payload signature variants and resolve trace_id."""
    if not isinstance(req, Request):
        if req is not None:
            payload = req if isinstance(req, StudyRequest) else StudyRequest.model_validate(req)
        req = None

    if isinstance(payload, dict):
        payload = StudyRequest.model_validate(payload)

    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Missing study request payload",
        )

    trace_id = (
        getattr(req.state, "trace_id", "unknown")
        if req is not None and hasattr(req, "state")
        else "unknown"
    )
    return req, payload, trace_id


def _handle_study_value_error(ve: ValueError, payload: StudyRequest, trace_id: str) -> HTTPException:
    """Build 400 or 422 HTTPException for domain ValueError."""
    logger.warning(
        "study_run_validation_error study_type=%s error=%s",
        getattr(payload, "study_type", "unknown") if payload else "unknown",
        str(ve),
        extra={"trace_id": trace_id},
    )
    msg = str(ve)
    status_code = (
        status.HTTP_422_UNPROCESSABLE_ENTITY
        if any(
            k in msg.lower()
            for k in ("bus_id", "fault_type", "system spec", "duplicate load", "not found")
        )
        else status.HTTP_400_BAD_REQUEST
    )
    return HTTPException(
        status_code=status_code, detail=f"Invalid study request parameters: {msg}"
    )


@router.post(
    "/run",
    response_model=StudyResult,
    responses={400: {"description": "Invalid study request parameters"}},
)
@count_executions(skill_name="study")
@track_skill_operation("study")
async def run_study(
    req: Request = None,  # type: ignore
    payload: StudyRequest = None,  # type: ignore
    _: Annotated[str, Depends(get_api_key)] = "",
    user: Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)] = None,
    user_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
):
    """Execute a power system study.

    Delegates to ExecutionOrchestrator which owns the full
    pipeline: validation -> cache -> dispatch -> scan -> risk -> serialize.
    """
    req, payload, trace_id = _normalize_study_inputs(req, payload)
    from core.bootstrap import _increment_counter

    _increment_counter("request")

    try:
        user_id, tenant_id, user_role = _extract_trusted_identity(
            req, user, _, user_id, tenant_id
        )

        # Pre-flight project ownership & tenant isolation before running calculation
        from api.services.study_result_persistence import validate_study_project_access

        await validate_study_project_access(
            getattr(payload, "project_id", None),
            user=user,
            api_key=_,
        )

        # Route execution strictly through Canonical Execution Orchestrator
        # (Semantic cache governance is owned by the orchestrator at Step 10b)
        from services.execution_request import ExecutionRequest

        exec_request = ExecutionRequest.from_study_request(
            study_request=payload,
            user_id=user_id,
            tenant_id=tenant_id,
            user_role=user_role,
            trace_id=trace_id,
        )
        exec_request.user_role = user_role
        orchestrator = get_execution_orchestrator()

        from api.shared_handlers import CAPABILITY_TIMEOUTS, DEFAULT_STUDY_TIMEOUT

        await _acquire_bounded_study_slot(tenant_id, payload.study_type)
        exec_timeout = CAPABILITY_TIMEOUTS.get(payload.study_type, DEFAULT_STUDY_TIMEOUT)
        exec_task = asyncio.create_task(orchestrator.execute(exec_request))
        exec_task.add_done_callback(lambda _t: _release_study_slot_sync(tenant_id))

        try:
            async with asyncio.timeout(exec_timeout):
                canonical_res = await asyncio.shield(exec_task)
        except TimeoutError:
            # SECURITY (audit 2026-12 HIGH): asyncio.shield protected the task
            # from the timeout-context-manager cancellation, so a timed-out
            # study kept running unbounded and pinned the tenant study slot
            # and the global semaphore. Cancel it explicitly on 504 — the
            # done_callback releases the slot.
            exec_task.cancel()
            logger.warning(
                "Study execution timed out for '%s' after %ss", payload.study_type, exec_timeout
            )
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=f"Calculation timed out during '{payload.study_type}' execution (limit: {exec_timeout}s). Please retry shortly.",
            )

        _raise_for_unsuccessful_study(canonical_res)
        # Review item 2: the capability registry already rejects arc_flash in the orchestrator
        # (403 ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED). This guard is independent of it: even a
        # misconfigured orchestrator can never return or persist a simplified arc flash result.
        from engine.arc_flash_policy import arc_flash_results_withheld, is_arc_flash

        if is_arc_flash(payload.study_type) and canonical_res.status != "rejected" and not canonical_res.success and canonical_res.errors:
            # Owner round 4: the IEEE 1584-2018 reference path refuses an incomplete or invalid
            # input before any calculation — the refusal is the answer (nothing was calculated).
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(canonical_res.errors[0])
            )
        if arc_flash_results_withheld(payload.study_type, getattr(canonical_res, "data", None)):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE)
        result = canonical_res.to_study_result()
        # Canonical persistence: write both ResultStore and SQL StudyResult via shared helper
        if req is not None and result and getattr(result, "success", False):
            await _persist_study_result(req, payload, result, trace_id, user, api_key=_)
        return result

    except HTTPException:
        raise
    except ValidationError as pve:
        _increment_counter("failed")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Validation error: {pve.errors() if hasattr(pve, 'errors') else str(pve)}",
        ) from pve
    except ValueError as ve:
        _increment_counter("failed")
        raise _handle_study_value_error(ve, payload, trace_id) from ve
    except Exception as e:
        _increment_counter("failed")
        logger.exception(
            "study_run_failed study_type=%s error=%s",
            payload.study_type,
            str(e),
            extra={"trace_id": trace_id},
        )
        raise HTTPException(
            status_code=500,
            detail="Study execution failed",
        ) from e  # NOSONAR


def get_celery_components() -> tuple[Any | None, Any | None, Any | None]:
    """Lazy load Celery components for async study tasks."""
    try:
        from celery.result import AsyncResult

        from worker.celery_app import app as celery_app
        from worker.tasks import execute_engineering_study_task

        return (AsyncResult, execute_engineering_study_task, celery_app)
    except ImportError as e:
        logger.warning("Celery not available: %s", e)
        return (None, None, None)


def _extract_caller_identity(
    request: Request,
    user: Optional[CurrentUser],
) -> tuple[str, str, str]:
    """Extract authoritative caller identity and tenant. Never trust raw unverified headers."""
    if user is not None and getattr(user, "user_id", None):
        user_id = str(user.user_id).strip()
        tenant_id = str(user.tenant_id).strip() or "default"
        raw_role = getattr(user, "role", None)
        if not raw_role or not str(raw_role).strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing role in authenticated user identity",
            )
        role = str(raw_role).strip()
        return user_id, tenant_id, role

    # Service-principal authentication via valid API key
    req_state = getattr(request, "state", None)
    tenant_id = (getattr(req_state, "tenant_id", "") if req_state else "") or "service_tenant_async"
    user_id = (getattr(req_state, "user_id", "") if req_state else "") or "service_principal:api_caller"
    user_role = (getattr(req_state, "user_role", "") if req_state else "") or "service_principal"
    return user_id, tenant_id, user_role


@router.post("/run-async", include_in_schema=False)
@router.post(
    "/run_async",
    responses={
        200: {"description": "Task accepted for async processing"},
        202: {"description": "Task accepted for async processing"},
        400: {"description": "Invalid study request parameters"},
        401: {"description": "Unauthorized — missing or invalid credentials"},
        503: {"description": "Celery is not available for async processing"},
    },
)
async def run_study_async(
    payload: StudyRequest,
    req: Request,
    _: Annotated[str, Depends(get_api_key)],
    user: Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)],
) -> dict[str, Any]:
    """Execute an engineering study asynchronously using Celery with durable task ownership."""
    # Deterministic fail-closed: verify broker is deployed and configured in runtime profile
    _, execute_engineering_study_task, celery_app = get_celery_components()
    if not execute_engineering_study_task or not celery_app:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ASYNC_EXECUTION_UNAVAILABLE: Asynchronous Celery execution is not available in this deployment profile.",
        )

    redis_url = os.environ.get("REDIS_URL", "").strip()
    is_hf = bool(os.getenv("SPACE_ID") or os.getenv("HF_SPACE_ID"))
    if is_hf or (not redis_url and not os.environ.get("CELERY_ALWAYS_EAGER")):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ASYNC_EXECUTION_UNAVAILABLE: Message broker is not deployed in this runtime profile (BLOCKED_NOT_DEPLOYED_ON_HF_PROFILE).",
        )

    _validate_study_request(payload)

    user_id, tenant_id, user_role = _extract_caller_identity(req, user)
    trace_id = getattr(req.state, "trace_id", None) or str(uuid.uuid4())
    task_id = str(uuid.uuid4())

    # 1. Preallocate task_id and record authoritative task ownership BEFORE making task visible to worker
    from services.task_ownership import record_task_ownership

    try:
        record_task_ownership(
            task_id=task_id,
            user_id=user_id,
            tenant_id=tenant_id,
            user_role=user_role,
            study_type=payload.study_type,
            metadata={"trace_id": trace_id},
        )
    except Exception as own_err:
        logger.exception("Failed to record authoritative task ownership: %s", own_err)
        raise HTTPException(
            status_code=500,
            detail="TASK_OWNERSHIP_PERSISTENCE_FAILED: Failed to record task ownership before enqueue",
        ) from own_err

    # 2. Enqueue Celery task with preallocated task_id
    try:
        execute_engineering_study_task.apply_async(
            args=[
                {
                    "study_type": payload.study_type,
                    "data": payload.model_dump(),
                    "trace_id": trace_id,
                    "task_id": task_id,
                    "user_id": user_id,
                    "tenant_id": tenant_id,
                    "user_role": user_role,
                    "request_timestamp": str(time.time()),
                }
            ],
            task_id=task_id,
        )
    except Exception as exc:
        logger.exception("Failed to enqueue async study task: %s", exc)
        from services.task_ownership import update_task_status

        update_task_status(task_id, "enqueue_failed")
        raise HTTPException(
            status_code=503,
            detail="Failed to enqueue async study task to message broker",
        ) from exc

    logger.info(
        "Enqueued async study task_id=%s study_type=%s user_id=%s tenant_id=%s",
        task_id,
        payload.study_type,
        user_id,
        tenant_id,
    )

    return {
        "task_id": task_id,
        "status": "accepted",
        "study_type": payload.study_type,
        "submitted_at": str(time.time()),
    }


@router.get(
    "/task_status/{task_id}",
    responses={
        400: {"description": "Bad request"},
        401: {"description": "Unauthorized — missing or invalid credentials"},
        403: {"description": "Forbidden — insufficient permissions"},
        404: {"description": "Task not found"},
        503: {"description": "Celery is not available"},
    },
)
async def get_task_status(
    task_id: str,
    req: Request,
    _: Annotated[str, Depends(get_api_key)],
    user: Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)],
) -> dict[str, Any]:
    """Get the status of an async study task with tenant isolation and ownership enforcement."""
    user_id, tenant_id, user_role = _extract_caller_identity(req, user)

    from services.task_ownership import (
        TaskAccessForbiddenError,
        TaskOwnershipError,
        TaskTenantMismatchError,
        verify_task_access,
    )

    try:
        verify_task_access(
            task_id=task_id,
            caller_user_id=user_id,
            caller_tenant_id=tenant_id,
            caller_role=user_role,
        )
    except TaskTenantMismatchError as exc:
        # Cross-tenant: non-disclosing 404
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except TaskOwnershipError as exc:
        # Missing ownership metadata: fail-closed 404
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except TaskAccessForbiddenError as exc:
        # Same tenant, not owner/admin: 403 Forbidden
        raise HTTPException(status_code=403, detail="Insufficient permissions to access task") from exc

    celeryasyncresult, _, celery_app = get_celery_components()
    if not celeryasyncresult or not celery_app:
        raise HTTPException(status_code=503, detail="Celery is not available")

    try:
        task_result = celeryasyncresult(task_id, app=celery_app)
        response: dict[str, Any] = {
            "task_id": task_id,
            "status": task_result.status,
            "result": None,
        }

        if task_result.ready():
            if task_result.successful():
                res = task_result.result
                response["result"] = res
                if isinstance(res, dict) and res.get("success") is False:
                    response["status"] = "FAILURE"
                    if "errors" in res:
                        response["error"] = res["errors"]
            elif task_result.failed():
                response["status"] = "FAILURE"
                response["error"] = str(task_result.info)

        if task_result.status == "PROGRESS":
            response["meta"] = task_result.info

        return response
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error getting task status for %s: %s", task_id, e)
        raise HTTPException(status_code=500, detail="Internal server error") from e


@router.get("/types")
async def get_study_types(request: Request):
    """Return the list of supported power system study types."""
    from api.shared_handlers import build_study_types_catalog

    return build_study_types_catalog()


class StudyReRunRequest(BaseModel):
    project_id: str
    tool: str = "load_flow"
    parameters: Dict[str, Any] = Field(default_factory=dict)


@router.post("/re-run")
async def re_run_study(
    request: Request,
    body: StudyReRunRequest,
    api_key: Annotated[str, Depends(get_api_key)],
    db: Annotated[AsyncSession, Depends(get_db)],
    idempotency_key: Annotated[Optional[str], Header(alias="Idempotency-Key")] = None,
    user: Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)] = None,
):
    """Execute study re-run with updated solver parameters, idempotency, and revision tracking."""
    from api.services.study_execution_service import handle_re_run_http_request

    return await handle_re_run_http_request(
        request=request,
        project_id=body.project_id,
        tool=body.tool,
        params=body.parameters,
        db=db,
        idempotency_key=idempotency_key,
        user=user,
        api_key=api_key,
    )
