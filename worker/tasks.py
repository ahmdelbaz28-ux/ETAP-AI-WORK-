"""
Celery tasks for executing heavy engineering computations.
These tasks run asynchronously to prevent blocking the API.
"""

from datetime import UTC, datetime
import logging
import os
import time
import uuid
from datetime import UTC, datetime

import numpy as np
from celery import (
    current_task,  # noqa: F401 — re-exported for tests that patch worker.tasks.current_task
)

# Import the study execution logic from the services
from services.study_service import StudyRequest, execute_study_logic
from worker.celery_app import app

# Module-level numpy Generator for reproducible non-crypto sampling.
# NOSONAR
_RNG = np.random.default_rng()  # NOSONAR

logger = logging.getLogger(__name__)

# Resource limits for large calculation simulation to prevent OOM / CPU DoS
MAX_CALCULATION_SIZE = 5000
MIN_CALCULATION_SIZE = 1
MAX_CALCULATION_ITERATIONS = 100
MIN_CALCULATION_ITERATIONS = 1


def _safe_update_task_state(state: str, meta: dict) -> None:
    """Safely update Celery task state only when running within an active Celery request context."""
    try:
        req = getattr(current_task, "request", None)
        if req and getattr(req, "id", None):
            current_task.update_state(state=state, meta=meta)
    except Exception:
        pass


@app.task(bind=True)
def execute_engineering_study_task(self, study_data: dict):
    """
    Execute an engineering study asynchronously.

    Args:
        study_data (dict): The study parameters and configuration

    Returns:
        dict: The study results
    """
    try:
        # Update task progress
        _safe_update_task_state(state="PROGRESS", meta={"status": "Starting study execution..."})

        study_type = study_data.get("study_type", "Unknown")
        logger.info("Starting engineering study: %s", study_type)

        # Build a proper StudyRequest from the dict
        trace_id = study_data.get("trace_id", str(uuid.uuid4()))
        start_time = time.perf_counter()

        # If 'data' key exists (from async endpoint), use it; otherwise use study_data directly
        payload_dict = study_data.get("data", study_data)
        payload = StudyRequest(**payload_dict) if isinstance(payload_dict, dict) else payload_dict

        from services.execution_request import ExecutionRequest
        from services.task_ownership import get_task_ownership

        # 1. Authoritative Task Identity: obtain exclusively from Celery request
        celery_req = getattr(current_task, "request", None)
        task_id = getattr(celery_req, "id", None)
        if not task_id or not str(task_id).strip():
            logger.error("Rejected task execution: missing authoritative Celery request.id")
            raise PermissionError("TASK_IDENTITY_INVALID: Authoritative Celery request.id is missing")

        task_id = str(task_id).strip()

        # 2. Reject if payload attempts to spoof or specify a conflicting task_id
        payload_task_id = str(study_data.get("task_id") or "").strip()
        if payload_task_id and payload_task_id != task_id:
            logger.error(
                "Rejected task execution: payload task_id '%s' differs from authoritative Celery request.id '%s'",
                payload_task_id,
                task_id,
            )
            raise PermissionError(
                f"TASK_IDENTITY_MISMATCH: Payload task_id '{payload_task_id}' does not match authoritative Celery request.id '{task_id}'"
            )

        # 3. Authoritative Ownership Lookup from database
        ownership = get_task_ownership(task_id)
        if not ownership:
            logger.error(
                "Rejected task execution: missing authoritative task ownership record for task_id=%s",
                task_id,
            )
            raise PermissionError(
                f"TASK_OWNERSHIP_MISSING: Authoritative task ownership record missing for task_id '{task_id}'. "
                "Cannot execute unverified task without durable server-side ownership."
            )

        # 4. Strict identity field validation — NEVER fabricate fallback identities
        user_id = str(ownership.get("user_id") or "").strip()
        tenant_id = str(ownership.get("tenant_id") or "").strip()
        user_role = str(ownership.get("user_role") or "").strip()

        if not user_id or user_id.lower() in ("anonymous", "unauthenticated", "none", "null"):
            raise PermissionError(
                f"TASK_OWNERSHIP_INVALID: Ownership record for task '{task_id}' lacks a valid user_id"
            )
        if not tenant_id or tenant_id.lower() in ("default", "none", "null"):
            raise PermissionError(
                f"TASK_OWNERSHIP_INVALID: Ownership record for task '{task_id}' lacks a valid tenant_id"
            )
        if not user_role or user_role.lower() in ("none", "null"):
            raise PermissionError(
                f"TASK_OWNERSHIP_INVALID: Ownership record for task '{task_id}' lacks a valid user_role"
            )

        # 5. Strict expiration validation before any calculation
        expires_at = ownership.get("expires_at")
        created_at = ownership.get("created_at")
        now_ts = time.time()
        is_expired = False
        if expires_at is not None:
            if isinstance(expires_at, (int, float)):
                is_expired = float(expires_at) <= now_ts
            elif isinstance(expires_at, datetime):
                exp_dt = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
                is_expired = exp_dt.timestamp() <= now_ts
            elif isinstance(expires_at, str):
                try:
                    exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                    if not exp_dt.tzinfo:
                        exp_dt = exp_dt.replace(tzinfo=UTC)
                    is_expired = exp_dt.timestamp() <= now_ts
                except Exception:
                    is_expired = False
        elif created_at is not None:
            if isinstance(created_at, (int, float)):
                is_expired = (float(created_at) + 14400) <= now_ts
            elif isinstance(created_at, datetime):
                c_dt = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
                is_expired = (c_dt.timestamp() + 14400) <= now_ts

        if is_expired:
            logger.error(
                "Rejected task execution: ownership record for task_id=%s expired at %s (now=%s)",
                task_id,
                expires_at,
                now_ts,
            )
            raise PermissionError(
                f"TASK_OWNERSHIP_EXPIRED: Task ownership record for task '{task_id}' expired at {expires_at}"
            )

        exec_request = ExecutionRequest.from_study_request(
            study_request=payload,
            user_id=user_id,
            tenant_id=tenant_id,
            user_role=user_role,
            trace_id=trace_id,
        )

        result = execute_study_logic(
            payload, trace_id=trace_id, start_time=start_time, execution_request=exec_request
        )

        logger.info("Completed engineering study: %s", study_type)

        if not getattr(result, "success", False):
            _safe_update_task_state(
                state="FAILURE",
                meta={
                    "status": "Study failed",
                    "error": getattr(result, "errors", ["Unknown study failure"]),
                    "result": result.model_dump(),
                },
            )
            return result.model_dump()

        _safe_update_task_state(
            state="SUCCESS",
            meta={
                "status": "Study completed successfully",
                "result": result.model_dump(),
            },
        )

        return result.model_dump()
    except Exception as exc:
        logger.exception("Error executing engineering study: %s", str(exc))
        _safe_update_task_state(
            state="FAILURE",
            meta={
                "status": "Study failed",
                "error": str(exc),
            },
        )
        raise exc


@app.task(bind=True)
def execute_etap_integration_task(self, etap_command: dict):
    """
    Execute ETAP COM integration task asynchronously.

    Args:
        etap_command (dict): The ETAP command parameters

    Returns:
        dict: The ETAP operation results
    """
    try:
        # Update task progress
        current_task.update_state(state="PROGRESS", meta={"status": "Starting ETAP integration..."})

        # Check if ETAP is enabled
        use_etap = os.environ.get("USE_ETAP", "false").lower() == "true"
        if not use_etap:
            return {"error": "ETAP integration is disabled", "result": None}

        logger.info("Starting ETAP integration: %s", etap_command.get("command", "Unknown"))

        from etap_integration.etap_provider import get_etap_provider

        provider = get_etap_provider()
        if hasattr(provider, "execute_command"):
            result = provider.execute_command(etap_command)  # type: ignore[reportAttributeAccessIssue]
        else:
            project_path = etap_command.get("project_path", "")
            from etap_integration.etap_provider import ETAPStudyType

            study_type_str = etap_command.get("command", "LOAD_FLOW").upper()
            try:
                study_type = ETAPStudyType(study_type_str)
            except ValueError:
                study_type = ETAPStudyType.LOAD_FLOW
            res = provider.execute_study(project_path, study_type)
            result = {
                "success": res.success,
                "data": res.data,
                "warnings": res.warnings,
                "errors": res.errors,
            }

        logger.info("Completed ETAP integration: %s", etap_command.get("command", "Unknown"))

        current_task.update_state(
            state="SUCCESS",
            meta={"status": "ETAP operation completed successfully", "result": result},
        )

        return result
    except Exception as exc:
        logger.exception("Error executing ETAP integration: %s", str(exc))
        current_task.update_state(
            state="FAILURE",
            meta={
                "status": "ETAP operation failed",
                "error": str(exc),
            },
        )
        raise exc


@app.task(bind=True)
def process_large_calculation_task(self, calculation_data: dict):
    """
    Process large calculations asynchronously.

    Args:
        calculation_data (dict): The calculation parameters

    Returns:
        dict: The calculation results
    """
    try:
        # Update task progress
        current_task.update_state(
            state="PROGRESS", meta={"status": "Starting large calculation..."}
        )

        logger.info("Starting large calculation: %s", calculation_data.get("type", "Unknown"))

        # Simulate a heavy calculation
        # In real implementation, this would contain the actual computational logic
        import numpy as np

        # Example: Heavy matrix computation with bounded size and iterations
        try:
            raw_size = int(calculation_data.get("size", 1000))
            raw_iterations = int(calculation_data.get("iterations", 100))
        except (ValueError, TypeError) as err:
            raise ValueError(f"Invalid size or iterations parameter: {err}") from err

        if raw_size < MIN_CALCULATION_SIZE or raw_size > MAX_CALCULATION_SIZE:
            raise ValueError(
                f"Calculation size {raw_size} exceeds allowed bounds [{MIN_CALCULATION_SIZE}, {MAX_CALCULATION_SIZE}]"
            )
        if (
            raw_iterations < MIN_CALCULATION_ITERATIONS
            or raw_iterations > MAX_CALCULATION_ITERATIONS
        ):
            raise ValueError(
                f"Calculation iterations {raw_iterations} exceeds allowed bounds [{MIN_CALCULATION_ITERATIONS}, {MAX_CALCULATION_ITERATIONS}]"
            )

        size = raw_size
        iterations = raw_iterations

        # Simulate computation progress
        for i in range(iterations):
            if i % 10 == 0:
                progress = (i / iterations) * 100
                current_task.update_state(
                    state="PROGRESS",
                    meta={
                        "status": f"Calculation in progress: {progress:.1f}%"
                    },  # NOSONAR S6711: numpy.random legacy function used for non-crypto simulation; np.random.Generator migration is tracked separately
                )

            # Perform some heavy computation
            matrix = _RNG.random((size, size))
            result_matrix = np.linalg.inv(matrix + np.eye(size))

        result = {
            "completed": True,
            "size": size,
            "iterations": iterations,
            "final_result_shape": result_matrix.shape,
            "message": "Large calculation completed successfully",
        }

        logger.info("Completed large calculation: %s", calculation_data.get("type", "Unknown"))

        current_task.update_state(
            state="SUCCESS",
            meta={"status": "Calculation completed successfully", "result": result},
        )

        return result
    except Exception as exc:
        logger.exception("Error processing large calculation: %s", str(exc))
        current_task.update_state(
            state="FAILURE",
            meta={
                "status": "Calculation failed",
                "error": str(exc),
            },
        )
        raise exc


@app.task(bind=False, name="worker.tasks.celery_heartbeat", ignore_result=True)
def celery_heartbeat():
    """Periodic heartbeat task — emits a log line every 60s for monitoring.

    This task is scheduled by Celery Beat and is used to confirm the worker
    pool is alive and processing tasks.  Prometheus / Grafana can alert when
    this metric stops appearing.
    """
    import socket

    hostname = socket.gethostname()
    logger.info(
        "celery_heartbeat worker=%s timestamp=%s",
        hostname,
        time.time(),
    )
    # Optionally push heartbeat to Redis for external monitoring
    try:
        import redis as _redis

        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        r = _redis.from_url(redis_url, socket_timeout=5)
        r.set(f"etap:worker:heartbeat:{hostname}", "alive", ex=120)
    except Exception:
        pass  # heartbeat is best-effort

    return {"status": "alive", "worker": hostname, "ts": time.time()}
