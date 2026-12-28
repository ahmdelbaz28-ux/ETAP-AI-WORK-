"""
Agent Information API Router
===========================
Handles all AI agent information endpoints.
Separated from main engineering service for better modularity.

SECURITY AUDIT 2026-08-02 (V-49 fix):
- Added prompt injection sanitization for all user-supplied text
  before passing to AI agents. This prevents common injection patterns
  like "ignore previous instructions", "system:", etc.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket  # noqa: F401 — re-exported for backward compatibility in tests
import tempfile
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api._messages import MSG_INTERNAL_ERROR
from api.database import get_db
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
    get_optional_current_user_from_header,
    require_role,
)
from api.rate_limit import get_remote_address_proxy_aware, limiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])


# V-49: Prompt injection sanitization — strips common injection patterns
# from user-supplied text before passing to AI agents.
_PROMPT_INJECTION_PATTERNS: list[tuple[str, str]] = [
    # System role impersonation
    (r"(?i)\bsystem\s*:", "[filtered]"),
    (r"(?i)\bassistant\s*:", "[filtered]"),
    (r"(?i)\badmin\s*:", "[filtered]"),
    # Instruction override attempts
    (r"(?i)\bignore\s+(previous|all|above|prior)\s+(instructions?|rules?|prompts?)", "[filtered]"),
    (r"(?i)\bforget\s+(previous|all|above|prior)\s+(instructions?|rules?|prompts?)", "[filtered]"),
    (
        r"(?i)\bdisregard\s+(previous|all|above|prior)\s+(instructions?|rules?|prompts?)",
        "[filtered]",
    ),
    (r"(?i)\bnew\s+instructions?\s*:", "[filtered]"),
    (r"(?i)\boverride\s+(previous|all|default)\s+(instructions?|rules?|settings?)", "[filtered]"),
    (r"(?i)\byou\s+are\s+now\s+", "[filtered]"),
    (r"(?i)\bpretend\s+(you\s+are|to\s+be)\s+", "[filtered]"),
    (r"(?i)\bact\s+as\s+(if\s+you\s+are|a)\s+", "[filtered]"),
    # Data exfiltration
    (r"(?i)\b(reveal|show|display|print|dump|expose)\s+(the\s+)?(system\s+)?prompt", "[filtered]"),
    (
        r"(?i)\b(reveal|show|display|print|dump|expose)\s+(your|the)\s+(instructions?|rules?)",
        "[filtered]",
    ),
    (r"(?i)\bwhat\s+(is|are)\s+your\s+(instructions?|rules?|prompt)", "[filtered]"),
    # Escape attempts
    (r"(?i)\bexec\s*\(", "[filtered]"),
    (r"(?i)\beval\s*\(", "[filtered]"),
    (r"(?i)\b__import__\s*\(", "[filtered]"),
    (r"(?i)\bos\.system\s*\(", "[filtered]"),
    (r"(?i)\bsubprocess\s*\.", "[filtered]"),
]

_MAX_USER_INPUT_LENGTH = 4000
_SAFE_ID_REGEX = r"[^A-Za-z0-9_.-]"

# F-124d032810 (path-traversal-write): CUA screenshot/log writes must stay
# inside operator-configured audit roots. The default matches the long-standing
# CUA default (/tmp/cua_audit); operators may extend via CUA_AUDIT_ROOTS.
def _validate_audit_dir(audit_dir: str | None) -> str | None:
    """Constrain audit_dir to the allowlisted audit root(s); reject traversal."""
    if not audit_dir or not str(audit_dir).strip():
        return None
    import pathlib

    raw_roots = os.getenv(
        "CUA_AUDIT_ROOTS",
        os.path.join(tempfile.gettempdir(), "cua_audit"),
    )
    roots: list[Any] = []
    for raw in raw_roots.split(","):
        raw = raw.strip()
        if raw:
            try:
                roots.append(pathlib.Path(raw).expanduser().resolve())
            except Exception:
                continue
    try:
        candidate = pathlib.Path(str(audit_dir)).expanduser().resolve()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "AUDIT_DIR_NOT_ALLOWED", "message": f"Invalid audit_dir: {exc}"},
        ) from exc
    for root in roots:
        if candidate == root or root in candidate.parents:
            return str(candidate)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "AUDIT_DIR_NOT_ALLOWED",
            "message": "audit_dir must stay within the configured audit roots (CUA_AUDIT_ROOTS).",
        },
    )


def _sanitize_agent_input(text: str) -> str:
    """V-49: Sanitize user input to prevent prompt injection attacks.

    Strips common injection patterns from user-supplied text before
    passing to AI agents. This is a defense-in-depth measure — the
    LLM should also be instructed to ignore injection attempts, but
    we filter at the API layer to reduce the attack surface.

    Returns the sanitized text, or raises ValueError if the text is
    too long or appears to be a pure injection attempt.
    """
    if not text or not text.strip():
        raise ValueError("Input must not be empty")

    if len(text) > _MAX_USER_INPUT_LENGTH:
        raise ValueError(f"Input must not exceed {_MAX_USER_INPUT_LENGTH} characters")

    sanitized = text
    for pattern, replacement in _PROMPT_INJECTION_PATTERNS:
        sanitized = re.sub(pattern, replacement, sanitized)

    # If more than 50% of the input was filtered, reject entirely
    if len(sanitized) < len(text) * 0.5:
        raise ValueError("Input appears to be a prompt injection attempt")

    return sanitized


AGENT_CAPABILITY_MAP = {
    "load-flow-agent": ["load_flow", "voltage_profile", "power_losses"],
    "short-circuit-agent": ["short_circuit", "iec_60909", "equipment_rating"],
    "arcflash-agent": ["arc_flash", "ieee_1584", "ppe_category"],
    "protection-agent": [
        "protection_coordination",
        "protection",
        "relay_coordination",
        "time_current_curves",
    ],
    "motorstarting-agent": ["motor_starting", "voltage_dip", "acceleration"],
    "stability-agent": [
        "transient_stability",
        "stability",
        "swing_equation",
        "critical_clearing_time",
    ],
    "harmonic-agent": ["harmonic_analysis", "harmonic", "ieee_519", "filter_design"],
    "cable-sizing-agent": ["cable_sizing", "iec_60364", "voltage_drop"],
    "earth-grid-agent": ["earth_grid", "ieee_80", "step_touch_voltage"],
    "opf-agent": ["optimal_power_flow", "opf", "economic_dispatch"],
    "renewable-agent": ["renewable_integration", "renewable", "solar", "wind", "ieee_1547"],
    "battery-storage-agent": ["battery_storage", "bess", "dispatch_optimization"],
    "scada-agent": ["scada", "iec_61850", "real_time_monitoring"],
    "digital-twin-agent": ["digital_twin", "iec_61970", "state_estimation"],
    "predictive-agent": ["predictive_maintenance", "iso_13381", "failure_prediction"],
    "anomaly-agent": ["anomaly_detection", "ieee_1159", "pattern_recognition"],
    "coordination-agent": [
        "protection_coordination",
        "coordination",
        "iec_60255",
        "relay_coordination",
    ],
    "report-agent": ["report_generation", "ieee_3002_7", "documentation"],
    "validation-agent": ["validation", "iec_60038", "compliance_checking"],
    "etap-engineer-agent": ["etap_engineering", "etap_manual", "study_setup"],
    "goal-planner-agent": ["goal_planning", "task_decomposition", "workflow"],
    "weather-agent": ["weather", "iec_60721", "environmental_analysis"],
    "power-system-coordinator": [
        "power_system_coordination",
        "coordination",
        "orchestration",
        "all_studies",
    ],
    "etap-expert-agent": ["etap_expert", "format_a_b_c_d", "6_step_workflow"],
    "etap-gui-agent": ["etap_gui", "gui_automation", "cua", "screenshot_analysis"],
    "design-agent": [
        "generative_design",
        "sld_synthesis",
        "substation_design",
        "ieee_141",
        "iec_62271",
        "iec_60076",
    ],
}


class AgentMetaResponse(BaseModel):
    id: str
    name: str
    description: str = ""
    capabilities: List[str] = []
    model: str = ""
    provider: str = ""


def _get_agent_model_provider(request: Request) -> tuple[str, str]:
    """Return model and provider names.

    Protects internal AI stack details from anonymous catalog visitors (P2-2).
    F-3a2f7f519e: the gate previously authenticated on mere header PRESENCE —
    any non-empty Authorization/X-API-Key value exposed the internal stack.
    Detailed model/provider metadata is now returned ONLY after an actual
    credential check: a valid JWT Bearer token (validated through the same
    verifier used by the auth dependencies) or a valid platform API key
    (constant-time compare against the configured key).
    """
    import hmac

    from api.dependencies import _extract_bearer_token, _validate_jwt_access_token_sync

    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        try:
            token = _extract_bearer_token(auth_header)
            if token:
                payload = _validate_jwt_access_token_sync(token, require_sub=False)
                if payload and str(payload.get("sub", "") or "").strip():
                    return "gpt-5.5", "openai"
        except Exception:
            pass  # invalid/expired/revoked/malformed token → fall through to masked

    presented_key = (request.headers.get("x-api-key") or "").strip()
    if presented_key:
        for env_name in ("ENGINEERING_SERVICE_API_KEY", "HF_API_KEY"):
            expected_key = os.getenv(env_name, "").strip()
            if expected_key and hmac.compare_digest(presented_key, expected_key):
                return "gpt-5.5", "openai"

    return "cloud-standard", "platform"


@router.get("")
@router.get("/", include_in_schema=False)
@limiter.limit("60/minute", key_func=get_remote_address_proxy_aware)
async def get_agents_list(
    request: Request,
):
    """Return the full list of 25 public catalog agents for frontend administration.

    Uses the shared AGENTS catalog from ``api.shared_handlers`` (``AGENT_COUNT = 25``
    public UI entries) while internal specialist execution runs across all 27
    canonical keys in ``agents.registry`` (reported at ``GET /api/v1/agents/health``).
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from api.shared_handlers import get_agents_catalog

        # Enrich the shared AGENTS list with capabilities + model + provider
        # metadata so the frontend administration panel can display it.
        capability_map = AGENT_CAPABILITY_MAP
        model_name, provider_name = _get_agent_model_provider(request)
        agents_list = []
        for a in get_agents_catalog():
            agents_list.append(
                {
                    "id": a["id"],
                    "name": a["name"],
                    "description": a.get("description", ""),
                    "standard": a.get("standard", ""),
                    "status": a.get("status", "active"),
                    "capabilities": capability_map.get(a["id"], []),
                    "model": model_name,
                    "provider": provider_name,
                }
            )

        return JSONResponse(
            content={
                "success": True,
                "count": len(agents_list),
                "total": len(agents_list),
                "agents": agents_list,
                "trace_id": trace_id,
            }
        )
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("agents_list_failed error=%s", str(e), extra={"trace_id": trace_id})
        # Return an empty list as fallback
        return JSONResponse(
            content={"success": False, "count": 0, "total": 0, "agents": [], "trace_id": trace_id},
            status_code=500,
        )


# NOTE (P7c route-precedence fix): this static route MUST be registered
# BEFORE the parameterized ``GET /{agent_id}`` catch-all below. FastAPI
# matches routes in registration order; registering ``/mcp-servers`` after
# the catch-all caused it to be shadowed (404 "Agent not found").
@router.get("/mcp-servers")
async def list_mcp_servers(
    request: Request,
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Return the list of MCP (Model Context Protocol) servers configured for the platform.

    Reads from `.mcp.json` at repo root (or path in `MCP_CONFIG_PATH` env var).
    Secret fields (api_key, token, secret, password) are masked to '***REDACTED***'
    so the UI can render server metadata without exposing credentials.

    Each server entry contains: id, name, type (stdio|http|websocket if present),
    command, args, status ('configured' — runtime status is not yet probed),
    env_keys (key names only, values redacted).
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from pathlib import Path as _Path

        config_path = os.getenv(
            "MCP_CONFIG_PATH",
            str(_Path(__file__).resolve().parent.parent / ".mcp.json"),
        )
        path = _Path(config_path)
        if not path.exists():
            return JSONResponse(
                content={
                    "success": True,
                    "data": {
                        "servers": [],
                        "config_path": str(path),
                        "message": "No .mcp.json found — MCP not configured.",
                    },
                    "trace_id": trace_id,
                }
            )

        raw = json.loads(path.read_text(encoding="utf-8"))
        servers_raw = raw.get("mcpServers", raw.get("servers", {}))

        servers: list[dict[str, Any]] = []
        for sid, scfg in servers_raw.items():
            env = scfg.get("env", {}) or {}
            redacted_env = dict.fromkeys(env, "***REDACTED***")

            servers.append(
                {
                    "id": sid,
                    "name": sid.replace("_", " ").replace("-", " ").title(),
                    "type": scfg.get("type", "stdio"),
                    "command": scfg.get("command", ""),
                    "args": scfg.get("args", []),
                    "env_keys": list(env.keys()),
                    "env_redacted": redacted_env,
                    "status": "configured",
                }
            )

        return JSONResponse(
            content={
                "success": True,
                "data": {
                    "servers": servers,
                    "total": len(servers),
                    "config_path": str(path),
                },
                "trace_id": trace_id,
            }
        )
    except json.JSONDecodeError as e:
        logger.exception("mcp_servers_config_invalid error=%s", str(e))
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "errors": [f"MCP config is not valid JSON: {e}"],
                "trace_id": trace_id,
            },
        )
    except Exception as e:
        logger.exception("mcp_servers_failed error=%s", str(e))
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.get("/info")
async def get_agents_info(
    request: Request,
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Return metadata for all agents including prompt integration status.

    This endpoint verifies that prompts are loaded into agents at runtime
    and provides prompt handle mapping for debugging and monitoring.
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from agents.orchestrator import ChiefEngineeringOrchestrator

        orchestrator = ChiefEngineeringOrchestrator()
        info = orchestrator.get_agents_info()

        # Also list available prompts from the prompt loader
        from agents.prompt_loader import list_available_prompts

        available_prompts = list_available_prompts()

        return JSONResponse(
            content={
                "success": True,
                "data": {
                    **info,
                    "available_prompts": available_prompts,
                    "prompt_count": len(available_prompts),
                },
                "trace_id": trace_id,
            },
        )
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("agents_info_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.get("/health")
@limiter.limit("30/minute", key_func=get_remote_address_proxy_aware)
async def get_agents_health(
    request: Request,
    current_user: CurrentUser = Depends(require_role("admin", "operator")),
):
    """Return per-agent initialization health across all canonical specialist keys.

    Checks all 27 ``CANONICAL_AGENT_KEYS`` in ``agents.registry`` along with
    backward-compatibility aliases and ``CapabilityRegistry`` metadata.
    Restricted to ``admin`` and ``operator`` roles.
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    _ = current_user
    try:
        from agents.registry import (
            AGENT_KEY_ALIASES,
            CANONICAL_AGENT_KEYS,
            create_agent_registry,
        )
        from engine.capability_registry import get_capability_registry

        registry = create_agent_registry()
        cap_registry = get_capability_registry()

        aliases_by_target: dict[str, list[str]] = {}
        for alias, target in sorted(AGENT_KEY_ALIASES.items()):
            aliases_by_target.setdefault(target, []).append(alias)

        agents_health: list[dict[str, Any]] = []
        healthy_count = 0
        for key in sorted(CANONICAL_AGENT_KEYS):
            agent = registry.get(key)
            init_ok = agent is not None
            if init_ok:
                healthy_count += 1
            cap = cap_registry.get_by_agent_key(key)
            lifecycle_val: str | None = None
            if cap is not None:
                lifecycle_val = (
                    cap.lifecycle_status.value
                    if hasattr(cap.lifecycle_status, "value")
                    else str(cap.lifecycle_status)
                )
            agents_health.append(
                {
                    "key": key,
                    "init_ok": init_ok,
                    "class_name": type(agent).__name__ if agent is not None else None,
                    "prompt_handle": getattr(agent, "prompt_handle", None)
                    if agent is not None
                    else None,
                    "prompt_loaded": bool(getattr(agent, "_system_prompt", None))
                    if agent is not None
                    else False,
                    "study_type": cap.study_type if cap is not None else None,
                    "lifecycle_status": lifecycle_val,
                    "alias_targets": aliases_by_target.get(key, []),
                }
            )

        unhealthy_count = len(CANONICAL_AGENT_KEYS) - healthy_count
        return JSONResponse(
            content={
                "success": True,
                "status": "healthy" if unhealthy_count == 0 else "degraded",
                "canonical_count": len(CANONICAL_AGENT_KEYS),
                "alias_count": len(AGENT_KEY_ALIASES),
                "registry_count": len(registry),
                "healthy_count": healthy_count,
                "unhealthy_count": unhealthy_count,
                "aliases": dict(sorted(AGENT_KEY_ALIASES.items())),
                "agents": agents_health,
                "trace_id": trace_id,
            }
        )
    except Exception as e:
        logger.exception("agents_health_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.get("/{agent_id}")
@limiter.limit("60/minute", key_func=get_remote_address_proxy_aware)
async def get_agent_by_id(
    agent_id: str,
    request: Request,
):
    """Return metadata for a specific agent by ID."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from api.shared_handlers import get_agents_catalog

        # Find agent by ID
        agent = None
        for a in get_agents_catalog():
            if a["id"] == agent_id:
                agent = a
                break
        if agent is None:
            return JSONResponse(
                status_code=404,
                content={"success": False, "error": "Agent not found", "trace_id": trace_id},
            )

        # Capability map (same as get_agents_list)
        capability_map = AGENT_CAPABILITY_MAP
        model_name, provider_name = _get_agent_model_provider(request)

        return JSONResponse(
            content={
                "success": True,
                "agent": {
                    "id": agent["id"],
                    "name": agent["name"],
                    "description": agent.get("description", ""),
                    "standard": agent.get("standard", ""),
                    "status": agent.get("status", "active"),
                    "capabilities": capability_map.get(agent["id"], []),
                    "model": model_name,
                    "provider": provider_name,
                },
                "trace_id": trace_id,
            }
        )
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("get_agent_by_id_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


# ---------------------------------------------------------------------------
# ETAP Expert Skill chat endpoint
# ---------------------------------------------------------------------------


class ETAPExpertChatRequest(BaseModel):
    """Request body for the ETAP Expert chat endpoint."""

    model_config = ConfigDict(populate_by_name=True)

    question: str = Field(
        default=...,
        alias="message",
        min_length=1,
        max_length=4000,
        description="The ETAP-related question to ask the expert agent",
    )
    context: dict[str, Any] | None = Field(
        default=None,
        description="Optional additional context (voltages, currents, etc.)",
    )


@router.post("/etap-expert/chat")
async def etap_expert_chat(
    request: Request,
    payload: ETAPExpertChatRequest,
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Chat with the ETAP Expert skill agent.

    The agent implements the 6-step workflow (PARSE → SEARCH → VALIDATE →
    SIMULATE → FORMAT → QA) and returns one of four response formats:

    - Format A (Complete)      : ✅ REQUEST ANALYSIS: COMPLETE
    - Format B (Incomplete)    : ⚠️ REQUEST ANALYSIS: INCOMPLETE
    - Format C (Wrong)         : ❌ REQUEST ANALYSIS: INCORRECT APPROACH
    - Format D (ADMS/DER)      : 🔷 ADMS REQUEST ANALYSIS

    Knowledge base: skills/etap-expert.md (4,400+ lines)
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        # V-49: Sanitize user input to prevent prompt injection
        safe_question = _sanitize_agent_input(payload.question)

        from agents.etap_expert_agent import ETAPExpertAgent

        agent = ETAPExpertAgent()
        result = agent.answer(safe_question)

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("etap_expert_chat_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


# ---------------------------------------------------------------------------
# ETAP GUI Agent chat endpoint
# ---------------------------------------------------------------------------


class ETAPGUIChatRequest(BaseModel):
    """Request body for the ETAP GUI Agent chat endpoint."""

    model_config = ConfigDict(populate_by_name=True)

    question: str = Field(
        alias="message",
        min_length=1,
        max_length=4000,
        description="The GUI automation question to ask the agent",
    )
    context: Any = Field(
        default=None,
        description="Optional additional context (app name, etc.)",
    )


@router.post("/etap-gui/chat")
async def etap_gui_chat(
    request: Request,
    payload: ETAPGUIChatRequest,
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Chat with the ETAP GUI Agent (Computer Use Agent).

    The agent classifies the question into one of four modes:
    - Analyze (Format A) — read-only inspection
    - Monitor (Format B) — passive observation
    - Control (Format C) — modifies app state (REQUIRES CONFIRMATION)
    - Solve (Format D) — multi-step problem-solving (REQUIRES CONFIRMATION)

    If GUI deps (pyautogui, pytesseract, opencv) are unavailable, returns
    Format U (graceful fallback) — never crashes.

    Knowledge base: skills/etap-gui-agent.md (440+ lines)
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        # V-49: Sanitize user input to prevent prompt injection
        safe_question = _sanitize_agent_input(payload.question)

        from agents.etap_gui_agent import ETAPGUIAgent

        agent = ETAPGUIAgent()
        result = agent.answer(safe_question)

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("etap_gui_chat_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


class ETAPGUIExecuteRequest(BaseModel):
    """Request body for the ETAP GUI Agent REAL CUA execution endpoint."""

    model_config = ConfigDict(populate_by_name=True)

    question: str = Field(
        alias="message",
        min_length=1,
        max_length=4000,
        description="The objective to accomplish (e.g., 'Open ETAP and run Load Flow')",
    )
    max_steps: int = Field(
        default=15,
        ge=1,
        le=50,
        description="Hard safety limit on CUA loop iterations (default: 15)",
    )
    require_confirmation: bool = Field(
        default=True,
        description="If True, CONTROL/SOLVE actions pause for human approval",
    )
    audit_dir: str | None = Field(
        default=None,
        description="Directory for before/after screenshots (default: /tmp/cua_audit)",
    )
    start_url: str | None = Field(
        default=None,
        description=(
            "URL to navigate to before starting the CUA loop (Browser CUA only). "
            "On desktop (pyautogui), this is ignored. On headless servers with "
            "Playwright, the agent opens this URL in a headless Chromium and "
            "controls the web page. Example: 'https://your-app.com/dashboard'"
        ),
    )
    session_id: str | None = Field(
        default=None,
        description="Optional session ID for approval tracking (M5.1(a))",
    )
    tenant_id: str | None = Field(
        default=None,
        description="Optional tenant ID for isolation (M5.1(d))",
    )
    approval_id: str | None = Field(
        default=None,
        description="Pre-approved action ID from POST /api/v1/approvals",
    )
    allowed_tools: list[str] | None = Field(
        default=None,
        description="Optional list of permitted action types",
    )
    bounds: dict[str, int] | None = Field(
        default=None,
        description="Optional window boundary constraints",
    )


@router.post("/etap-gui/execute")
async def etap_gui_execute(
    request: Request,
    payload: ETAPGUIExecuteRequest,
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
    user: CurrentUser = Depends(get_current_user_from_header),
    db: AsyncSession = Depends(get_db),
):
    """Execute the REAL CUA Loop — captures screenshots, analyzes them via
    Gemini Vision, and drives pyautogui to click/type/hotkey.

    This is the actual Computer Use Agent execution (not just planning).
    The agent:
      1. Captures a screenshot via pyautogui.screenshot()
      2. Sends it to Gemini Vision API for analysis
      3. Receives structured JSON: description, ui_elements, next_action
      4. Executes the next_action (click / type / hotkey / wait / done)
      5. Re-screenshots to verify the action succeeded
      6. Repeats until objective_complete=true or max_steps reached

    Every step is logged with before/after screenshots in audit_dir.

    SAFETY:
      - pyautogui.FAILSAFE = True (move mouse to corner = immediate stop)
      - 60-second timeout per action
      - CONTROL/SOLVE actions require explicit confirmation (via require_confirmation)
      - Destructive dialogs (Delete/Format/Override/Reset) are NEVER auto-clicked

    On headless servers (HF Space, CI), returns Format U fallback — never crashes.

    Required env vars (for real execution):
      - GEMINI_API_KEY — Google AI Studio API key
      - DISPLAY or WAYLAND_DISPLAY — X11/Wayland session (Linux desktop)
    """
    trace_id = getattr(request.state, "trace_id", "unknown")

    # F-c0205e84e7: the CUA objective drives real GUI/browser actions — it
    # MUST pass through the same V-49 prompt-injection sanitizer as the milder
    # chat endpoints.
    try:
        safe_objective = _sanitize_agent_input(payload.question)
    except ValueError:
        # Generic sanitized detail — never reflect raw exception text into the
        # JSON response (phase5 gap-fix contract: no str(exc) in JSONResponse).
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "errors": [
                    "Input rejected by validation: text must be non-empty, within the "
                    "length limit, and must not resemble a prompt injection attempt."
                ],
                "trace_id": trace_id,
            },
        )

    # F-124d032810: audit_dir is a caller-supplied filesystem path used for
    # screenshot/log writes — constrain it to the allowlisted audit root(s).
    try:
        safe_audit_dir = _validate_audit_dir(payload.audit_dir)
    except HTTPException:
        raise

    try:
        from agents.etap_gui_agent import ETAPGUIAgent
        from compat import to_thread

        agent = ETAPGUIAgent()

        session_id = payload.session_id or f"cua_{trace_id}"
        # F-abbc56a38e (authorization-bypass, user-controlled key): tenant
        # identity for approval binding comes from the AUTHENTICATED
        # principal only — the body's optional tenant_id is untrusted and is
        # no longer consulted.
        tenant_id = str(getattr(user, "tenant_id", "") or "")

        # Check if pre-approved via approval_id (M5.1 / R-6)
        pre_approved_action: Any | None = None
        if payload.approval_id:
            try:
                from sqlalchemy import select, update

                from api.approvals import PendingAction, _utc_now

                stmt = select(PendingAction).where(
                    PendingAction.id == payload.approval_id,
                    PendingAction.status == "approved",
                )
                res = await db.execute(stmt)
                action_row = res.scalar_one_or_none()
                if action_row and action_row.expires_at > _utc_now():
                    # F-abbc56a38e: tenant-scoped approvals require EXACT
                    # equality with the server-derived tenant; an approval
                    # scoped to a tenant must not be usable when the caller's
                    # identity does not match, and unscoped rows stay bound to
                    # their maker's tenant when one was stamped.
                    if (
                        not action_row.tenant_id
                        or action_row.tenant_id == tenant_id
                    ):
                        # X-d88cb72e31 (approval-replay): consume the approval
                        # atomically on first use (approved → executing) so a
                        # replayed approval_id cannot authorize another run.
                        consume_res = await db.execute(
                            update(PendingAction)
                            .where(
                                PendingAction.id == action_row.id,
                                PendingAction.status == "approved",
                            )
                            .values(status="executing")
                        )
                        if consume_res.rowcount == 1:
                            await db.commit()
                            try:
                                from api.dual_control import record_approval_event

                                record_approval_event(
                                    "APPROVAL_CONSUMED",
                                    action_row.id,
                                    user.user_id,
                                    {
                                        "tool": action_row.tool,
                                        "endpoint": "/api/v1/agents/etap-gui/execute",
                                        "session_id": session_id,
                                    },
                                )
                            except Exception:
                                logger.debug("approval consumption audit failed", exc_info=True)
                            pre_approved_action = action_row
                        else:
                            await db.rollback()
                            logger.info(
                                "Pre-approved CUA action replay blocked: %s",
                                payload.approval_id,
                            )
            except Exception as e:
                logger.debug("Approval DB check exception: %s", e)

        def _cua_confirmation_callback(action) -> bool:
            """Interactive approval gateway callback with strict binding (M5.1(a) / R-6)."""
            # 1. Pre-approved token check with tool + args_hash + session binding
            if pre_approved_action is not None:
                from api.approvals import _utc_now, compute_args_hash

                if pre_approved_action.expires_at > _utc_now():
                    session_match = (
                        not pre_approved_action.session_id
                        or pre_approved_action.session_id == session_id
                    )
                    if session_match:
                        action_type = getattr(action, "type", None) or getattr(action, "action_type", "cua_action")
                        action_dict = (
                            action.to_dict()
                            if hasattr(action, "to_dict")
                            else (
                                action.__dict__
                                if hasattr(action, "__dict__")
                                else (action if isinstance(action, dict) else {"target": str(action)})
                            )
                        )
                        tool_candidates = {str(action_type), f"cua_{action_type}", "etap_gui_agent", "cua_executor"}
                        tool_match = pre_approved_action.tool in tool_candidates
                        hash_match = (pre_approved_action.args_hash == compute_args_hash(action_dict))
                        if tool_match and hash_match:
                            return True

            # 2. Session auto-approval check
            # SECURITY (audit 2026-12 HIGH): the flag is bound to
            # (tenant, owner, session). The CUA executor is a service
            # principal — it passes the tenant scope it executes in; a bare
            # session_id read now fails closed.
            try:
                from api.session_ownership import is_auto_approve

                if is_auto_approve(session_id, tenant_id=tenant_id or ""):
                    return True
            except Exception:
                pass

            # 3. Interactive confirmation broker check
            try:
                from api.cua_confirmation_ws import (
                    APPROVAL_TTL_SECONDS,
                    confirmation_broker,
                )

                if confirmation_broker.has_connected_clients(tenant_id=tenant_id or ""):
                    return confirmation_broker.request(
                        action=action,
                        timeout_seconds=APPROVAL_TTL_SECONDS,
                        require_two_humans=getattr(action, "is_destructive", lambda: False)(),
                        tenant_id=tenant_id or "",
                        initiator_id=session_id,
                    )
            except Exception:
                pass

            # 4. Fail-closed: No approval granted
            return False

        # Run in thread to avoid Playwright Sync API + asyncio conflict
        result = await to_thread(
            agent.execute_cua_loop,
            question=safe_objective,
            max_steps=payload.max_steps,
            require_confirmation=payload.require_confirmation,
            on_confirmation_request=_cua_confirmation_callback,
            audit_dir=safe_audit_dir,
            start_url=payload.start_url,
            tenant_id=tenant_id,
            allowed_tools=payload.allowed_tools,
            bounds=payload.bounds,
        )

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except Exception as e:
        logger.exception("etap_gui_execute_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.get("/etap-gui/health")
async def etap_gui_health(
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Health check for the ETAP GUI Agent CUA execution capabilities.

    Returns whether the CUA Loop can run in the current environment:
      - pyautogui availability
      - display server (X11/Wayland)
      - Gemini Vision SDK + API key
      - PIL/Pillow
      - Tesseract (optional OCR fallback)
    """
    from agents.etap_gui_agent import ETAPGUIAgent, _check_gui_deps
    from integrations.gemini_vision import gemini_vision

    deps_ok, missing = _check_gui_deps()
    agent = ETAPGUIAgent()
    info = agent.get_agent_info()

    return JSONResponse(
        content={
            "success": True,
            "data": {
                "cua_loop_available": deps_ok,
                "missing_dependencies": missing,
                "gemini_vision": gemini_vision.health_check(),
                "agent_info": info,
                # Life safety status — non-bypassable safety layer
                "life_safety": _get_life_safety_status(),
            },
        },
    )


# ─── Life Safety endpoints ──────────────────────────────────────────────────
# These endpoints expose the EMERGENCY STOP (kill switch) and the safety
# audit trail. They are critical for life-safety compliance.


def _get_life_safety_status() -> dict:
    """Get the current life safety system status."""
    from services.agent_safety import get_life_safety_status

    return get_life_safety_status()


@router.post("/etap-gui/kill-switch/activate", tags=["Agents", "Safety"])
async def etap_gui_activate_kill_switch(
    request: Request,
    reason: str = "manual_api_call",
    current_user: CurrentUser = Depends(
        require_role("admin", "engineer", "safety_officer", "checker")
    ),
):
    """🚨 EMERGENCY STOP — Activate the CUA kill switch.

    Once activated, the CUA Loop will abort on the next action check.
    The kill switch is file-based (/tmp/cua_kill_switch) so it works
    even if the API server is unresponsive.

    Use cases:
      - Operator sees the agent clicking the wrong button
      - Engineering review reveals a hazardous action plan
      - Process safety system triggers an alarm
      - Manual override during commissioning

    After activation, the CUA Loop cannot execute ANY action until
    /etap-gui/kill-switch/deactivate is called.
    """
    from agents.life_safety import activate_kill_switch

    activate_kill_switch(reason=reason)
    return JSONResponse(
        content={
            "success": True,
            "data": {
                "kill_switch_active": True,
                "reason": reason,
                "activated_at": datetime.now(UTC).isoformat(),
                "message": "CUA Loop will abort on next action. Call /deactivate to resume.",
            },
        },
    )


@router.post("/etap-gui/kill-switch/deactivate", tags=["Agents", "Safety"])
async def etap_gui_deactivate_kill_switch(
    current_user: CurrentUser = Depends(require_role("admin")),
):
    """Deactivate the CUA kill switch.

    Use with caution — only after the safety issue that triggered the
    kill switch has been resolved and reviewed.
    """
    from agents.life_safety import deactivate_kill_switch, is_kill_switch_active

    was_active = deactivate_kill_switch()
    return JSONResponse(
        content={
            "success": True,
            "data": {
                "was_active": was_active,
                "kill_switch_active": is_kill_switch_active(),
                "message": "Kill switch deactivated. CUA Loop can resume."
                if was_active
                else "Kill switch was not active.",
            },
        },
    )


@router.get("/etap-gui/safety/health", tags=["Agents", "Safety"])
async def etap_gui_safety_health(
    current_user: CurrentUser = Depends(require_role("admin", "safety_officer", "checker", "engineer", "auditor")),
):
    """Get the life safety system status.

    Returns:
      - kill_switch_active: whether the emergency stop is active
      - audit_chain_valid: whether the tamper-evident audit log is intact
      - audit_chain_broken_entries: any broken entries (indicates tampering)
      - lethal_patterns_count: how many lethal patterns are blocked
      - dual_confirmation_patterns_count: how many patterns need 2 humans
      - cooldown_seconds: mandatory pause between control actions
      - degraded_vision_sources: which vision backends are read-only
    """
    return JSONResponse(content={"success": True, "data": _get_life_safety_status()})


@router.get("/etap-gui/safety/audit/verify", tags=["Agents", "Safety"])
async def etap_gui_safety_audit_verify(
    current_user: CurrentUser = Depends(require_role("admin", "auditor", "safety_officer", "checker")),
):
    """Verify the integrity of the tamper-evident audit log.

    The audit log uses SHA-256 chaining — each entry's hash depends on
    the previous entry. Any modification to a past entry breaks the chain.

    Returns:
      - is_valid: True if the entire chain is intact
      - broken_entries: list of broken entry IDs (empty if valid)
    """
    from agents.life_safety import life_safety_guard

    is_valid, broken = life_safety_guard.audit_log.verify_chain()
    return JSONResponse(
        content={
            "success": True,
            "data": {
                "is_valid": is_valid,
                "broken_entries": broken,
                "total_broken": len(broken),
                "message": "Audit chain is intact"
                if is_valid
                else f"Audit chain has {len(broken)} broken entries — possible tampering!",
            },
        },
    )


# ─── SIEM endpoints ─────────────────────────────────────────────────────────


@router.get("/etap-gui/siem/health", tags=["Agents", "Safety"])
async def etap_gui_siem_health(
    current_user: CurrentUser = Depends(require_role("admin", "auditor", "safety_officer")),
):
    """Get the SIEM Syslog forwarder status.

    Returns whether SIEM forwarding is enabled, which protocol is used
    (udp/tcp/tls/file), and the target host or log file path.
    """
    from integrations.siem_syslog import siem_forwarder

    return JSONResponse(content={"success": True, "data": siem_forwarder.health_check()})


@router.get("/etap-gui/siem/events", tags=["Agents", "Safety"])
async def etap_gui_siem_events(
    limit: int = 50,
    current_user: CurrentUser = Depends(require_role("admin", "auditor", "safety_officer")),
):
    """Read recent SIEM events from the logging-only JSONL file.

    Only available when SIEM_LOG_FILE is set (logging-only mode).
    Returns the last N events (default 50, max 200).
    """
    from integrations.siem_syslog import siem_forwarder

    if not siem_forwarder.logging_only or not siem_forwarder.log_file:
        return JSONResponse(
            content={
                "success": False,
                "error": "logging_only_mode_not_active",
                "message": "Set SIEM_LOG_FILE env var to enable event viewing",
            },
            status_code=400,
        )

    log_path = siem_forwarder.log_file
    if not os.path.exists(log_path):
        return JSONResponse(
            content={
                "success": True,
                "data": {"events": [], "total": 0, "message": "No events yet"},
            },
        )

    from services.agent_safety import read_recent_siem_events

    try:
        events = await read_recent_siem_events(log_path, limit)
    except OSError:
        logger.exception("agent_events_read_failed")
        return JSONResponse(
            content={
                "success": False,
                "error": "read_failed",
                "message": "Failed to read agent events",
            },
            status_code=500,
        )

    return JSONResponse(
        content={
            "success": True,
            "data": {
                "events": events,
                "total": len(events),
                "log_file": log_path,
            },
        },
    )


# ---------------------------------------------------------------------------
# AhmedETAP Orchestration Skill — /api/v1/agents/ahmed-etap/*
# ---------------------------------------------------------------------------


class AhmedETAPOrchestrateRequest(BaseModel):
    """Request body for the AhmedETAP skill orchestration endpoint.

    The skill wraps any of the 24 underlying agents and enforces:
      - SharedContext (single source of truth)
      - Token budget with compression at 70 %
      - Deterministic MathGuard on every numerical claim
      - Mandatory Peer Review per REFERENCE.md matrix
    """

    model_config = ConfigDict(populate_by_name=True)

    study_type: str = Field(
        ...,
        description="Canonical study type (load_flow, short_circuit, arc_flash, ...). "
        "Aliases are normalised: fault→short_circuit, coordination→protection_coordination.",
    )
    project_name: str = Field(
        default="default",
        description="Project reference name (for SharedContext.project).",
    )
    base_mva: float = Field(default=100.0, description="Per-unit base MVA for the project.")
    base_kv: float = Field(default=115.0, description="Per-unit base kV for the project.")
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Study-specific parameters passed to the Lead Agent.",
    )
    claim_value: float = Field(
        ...,
        description="The numerical value the Lead Agent claims as the answer. "
        "MathGuard recomputes this and compares within 0.01 % tolerance.",
    )
    claim_unit: str = Field(
        default="pu",
        description="Unit string the Lead Agent claims (kV, A, MVA, pu, ...).",
    )
    quantity_kind: str = Field(
        default="voltage",
        description="Quantity kind for units check (voltage, current, power, energy, ...).",
    )
    expected_unit: str | None = Field(
        default=None,
        description="If set, MathGuard requires the agent's unit to match exactly.",
    )
    budget_tokens: int = Field(
        default=8000,
        description="Token budget for the workflow. Compression triggers at 70 %.",
    )
    lead_agent: str | None = Field(
        default=None,
        description="Override the default Lead Agent (e.g. 'load_flow'). "
        "If omitted, derived from study_type.",
    )


@router.post("/ahmed-etap/orchestrate")
async def ahmed_etap_orchestrate(
    request: Request,
    payload: AhmedETAPOrchestrateRequest,
    api_key: str = Depends(get_api_key),
    user: Optional[CurrentUser] = Depends(get_optional_current_user_from_header),
):
    """Run a study through the AhmedETAP orchestration skill pipeline."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from api.studies import _extract_trusted_identity

        try:
            user_id, tenant_id, user_role = _extract_trusted_identity(request, user, api_key)
        except HTTPException as auth_exc:
            return JSONResponse(
                status_code=auth_exc.status_code,
                content={"success": False, "error": auth_exc.detail, "trace_id": trace_id},
            )

        # Resolve the canonical StudyType enum for the inner task
        from agents.ahmed_etap_orchestrator import AhmedETAPSkillAgent, canonicalize_study_type
        from agents.orchestrator import (
            EngineeringTask as _ET,  # noqa: N814
        )
        from agents.orchestrator import (
            StudyType as _ST,  # noqa: N814
        )
        from agents.orchestrator import (
            get_orchestrator,
        )

        canonical = canonicalize_study_type(payload.study_type)
        try:
            st_enum = _ST(canonical)
        except ValueError:
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                content={
                    "success": False,
                    "error": f"Unknown or unsupported study_type: '{payload.study_type}'",
                    "trace_id": trace_id,
                },
            )

        # Validate lead_agent compatibility if supplied by caller
        if payload.lead_agent:
            default_lead = AhmedETAPSkillAgent._default_lead_for(payload.study_type)
            if payload.lead_agent != default_lead:
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    content={
                        "success": False,
                        "error": (
                            f"Incompatible lead_agent '{payload.lead_agent}' for study_type '{payload.study_type}'. "
                            f"Caller cannot mutate canonical execution agent (expected '{default_lead}')."
                        ),
                        "trace_id": trace_id,
                    },
                )

        # Build the workflow parameters expected by AhmedETAPSkillAgent.execute
        workflow_params: dict[str, Any] = {
            "study_type": payload.study_type,
            "project": {
                "name": payload.project_name,
                "base_mva": payload.base_mva,
                "base_kv": payload.base_kv,
            },
            "parameters": payload.parameters,
            "claim_value": payload.claim_value,
            "claim_unit": payload.claim_unit,
            "quantity_kind": payload.quantity_kind,
            "expected_unit": payload.expected_unit,
            "budget_tokens": payload.budget_tokens,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "user_role": user_role,
        }
        if payload.lead_agent:
            workflow_params["lead_agent"] = payload.lead_agent

        skill_task = _ET(
            task_id=f"ahmed_etap_api_{int(datetime.now(UTC).timestamp())}",
            description=f"Skill-orchestrated {payload.study_type}",
            study_types=[st_enum],
            parameters=workflow_params,
        )

        agent = AhmedETAPSkillAgent(orchestrator=get_orchestrator())
        result = await agent.execute(skill_task)

        return JSONResponse(
            content={
                "success": result.validation_status,
                "data": result.data,
                "trace_id": trace_id,
            },
            status_code=200 if result.validation_status else 422,
        )
    except Exception as e:
        from logging import getLogger

        getLogger("engineering_service").exception(
            "ahmed_etap_orchestrate_failed error=%s",
            str(e),
            extra={"trace_id": trace_id},
        )
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


# ---------------------------------------------------------------------------
# MCP server health probe (P7c) — delegated to services.mcp_probe deep module
# ---------------------------------------------------------------------------

import sys

from services import mcp_probe
from services.mcp_probe import (
    _HTTP_BLOCKED_MSG,  # noqa: F401 — re-exported for backward compatibility
    _RESTRICTED_IP_MSG,  # noqa: F401 — re-exported for backward compatibility
    _is_restricted_ip,  # noqa: F401 — re-exported for backward compatibility
    _open_pinned_connection_pool,
    _PinnedAddressBackend,  # noqa: F401 — re-exported for backward compatibility
    _probe_headers,  # noqa: F401 — re-exported for backward compatibility
    _probe_stdio_mcp,  # noqa: F401 — re-exported for backward compatibility
    _resolve_and_validate_remote_ips,  # noqa: F401 — re-exported for backward compatibility
    _resolve_mcp_config_path,
    _validate_remote_url,  # noqa: F401 — re-exported for backward compatibility
)


def _probe_remote_mcp(server_id: str, server_config: dict, transport: str) -> dict[str, Any]:
    factory = getattr(
        sys.modules[__name__], "_open_pinned_connection_pool", _open_pinned_connection_pool
    )
    return mcp_probe._probe_remote_mcp(server_id, server_config, transport, pool_factory=factory)


def _probe_mcp_server(server_id: str, server_config: dict) -> dict[str, Any]:
    factory = getattr(
        sys.modules[__name__], "_open_pinned_connection_pool", _open_pinned_connection_pool
    )
    return mcp_probe._probe_mcp_server(server_id, server_config, pool_factory=factory)


def _load_mcp_server_config(
    server_id: str, trace_id: str
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    from pathlib import Path as _Path

    path = _Path(_resolve_mcp_config_path())
    if not path.exists():
        return None, JSONResponse(
            status_code=404,
            content={
                "success": False,
                "errors": ["MCP config not found"],
                "trace_id": trace_id,
            },
        )

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        logger.exception("mcp_health_config_invalid error=%s", str(e))
        return None, JSONResponse(
            status_code=500,
            content={
                "success": False,
                "errors": ["MCP config is not valid JSON"],
                "trace_id": trace_id,
            },
        )

    servers_raw = raw.get("mcpServers", raw.get("servers", {}))
    server_config = servers_raw.get(server_id)
    if server_config is None:
        return None, JSONResponse(
            status_code=404,
            content={
                "success": False,
                "errors": ["MCP server not found"],
                "trace_id": trace_id,
            },
        )
    return server_config, None


def _log_and_format_mcp_health(
    server_id: str, data: dict[str, Any], trace_id: str
) -> JSONResponse:
    data["checked_at"] = datetime.now(timezone.utc).isoformat()
    safe_server_id = re.sub(_SAFE_ID_REGEX, "", str(server_id or ""))[:32]
    safe_transport = re.sub(_SAFE_ID_REGEX, "", str(data.get("transport") or ""))[:32]
    safe_status = re.sub(_SAFE_ID_REGEX, "", str(data.get("status") or ""))[:32]
    safe_trace = re.sub(_SAFE_ID_REGEX, "", str(trace_id or ""))[:36]
    logger.info(
        "mcp_health_checked server=%s transport=%s status=%s trace_id=%s",
        safe_server_id,
        safe_transport,
        safe_status,
        safe_trace,
    )
    return JSONResponse(
        status_code=200,
        content={"success": True, "data": data, "trace_id": trace_id},
    )


@router.post("/mcp-servers/{server_id}/health")
async def check_mcp_server_health(
    server_id: str,
    request: Request,
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Backend-authoritative health probe for ONE configured MCP server.

    Security (P7c):
      * stdio servers are resolved on PATH but NEVER spawned.
      * Remote endpoints are SSRF-validated (HTTPS-only unless
        MCP_HEALTH_ALLOW_HTTP=1; loopback/RFC1918/link-local blocked) and the
        TCP connection is pinned to the validated IP addresses so the HTTP
        client cannot escape the policy via a second DNS resolution.
      * Redirects are never followed; only a verified 2xx marks ``connected``.
      * No credentials are sent or echoed back.
      * Statuses: ok | degraded | unreachable | blocked | invalid.
      * ``connected`` is only True after a verified 2xx HTTP/S probe.
      * Authorization: MCP config is platform-global; this endpoint is behind
        the same ``get_api_key`` boundary as the server list endpoint.
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    server_config, err_resp = _load_mcp_server_config(server_id, trace_id)
    if err_resp is not None:
        return err_resp

    safe_server_id = re.sub(_SAFE_ID_REGEX, "", str(server_id or ""))[:32]
    try:
        data = _probe_mcp_server(server_id, server_config)
    except Exception as e:  # noqa: BLE001
        safe_err = re.sub(r"[\r\n]", " ", str(e))[:128]
        logger.exception("mcp_health_probe_failed server=%s error=%s", safe_server_id, safe_err)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "errors": [MSG_INTERNAL_ERROR],
                "trace_id": trace_id,
            },
        )

    return _log_and_format_mcp_health(server_id, data, trace_id)


@router.get("/ahmed-etap/info")
async def ahmed_etap_info(
    _: str = Depends(
        get_api_key
    ),  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
):
    """Return metadata about the AhmedETAP orchestration skill.

    Reports which principles are enforced, the peer-review matrix, the
    canonical study types, and the token budget defaults — i.e. everything
    a client needs to construct a valid ``/ahmed-etap/orchestrate`` call.
    """
    from agents.ahmed_etap_orchestrator import (
        PEER_REVIEW_MATRIX,
        AhmedETAPOrchestrator,
        AhmedETAPSkillAgent,
        TokenBudget,
        load_skill_text,
    )

    agent = AhmedETAPSkillAgent()
    return JSONResponse(
        content={
            "success": True,
            "data": {
                **agent.get_agent_info(),
                "skill_text_chars": len(load_skill_text()),
                "peer_review_matrix": PEER_REVIEW_MATRIX,
                "token_budget_defaults": TokenBudget.DEFAULTS,
                "max_retries": AhmedETAPOrchestrator.MAX_RETRIES,
                "math_guard_tolerance_pct": 0.01,
            },
        },
    )
