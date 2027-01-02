"""
services/execution_policy.py — Central Authoritative Execution Policy Engine.

Unifies all capability execution policy checks across all execution entry points:
- ExecutionOrchestrator.execute
- AgentEngineeringExecutor.execute
- StudyExecutor._dispatch & _dispatch_agent
- api/studies.py
- services/study_service.py
- worker/tasks.py
- api/agents.py

Mandatory Sequence Enforced Before Any Agent/Solver Construction:
1. Canonical Alias Normalization
2. Capability Definition Lookup
3. Tenant Identity Validation
4. Lifecycle Status Enforcement (DISABLED, UNAVAILABLE, INTERNAL, PILOT, EXPERIMENTAL, PRODUCTION)
5. Authoritative Feature Flag State
6. Authenticated Role Authorization
7. Server-Side Pilot Entitlement Grant (for PILOT / EXPERIMENTAL)
8. Dual-Control Maker-Checker Approval (where required)
"""

from __future__ import annotations

import logging
from typing import Dict, Optional, Tuple

import api.feature_flags as feature_flags_mod
from engine.capability_registry import (
    CapabilityDefinition,
    get_capability_registry,
)
from services.pilot_entitlements import get_pilot_store

logger = logging.getLogger("execution_policy")

CANONICAL_ALIASES: Dict[str, str] = {
    "fault": "short_circuit",
    "fault_analysis": "short_circuit",
    "coordination": "protection_coordination",
    "harmonic": "harmonic_analysis",
    "opf": "optimal_power_flow",
    "protection": "protection_coordination",
    "ahmed_etap": "ahmed_etap_orchestration",
}


def evaluate_canonical_execution_policy(
    capability_id: str,
    user_id: str = "",
    tenant_id: str = "",
    user_role: str = "",
    is_public_ingress: bool = True,
    approval_verified: bool = False,
    approval_error: Optional[str] = None,
) -> Tuple[bool, str, str, Optional[CapabilityDefinition]]:
    """Evaluate canonical execution policy before constructing agents or invoking solvers.

    Returns:
        (allowed: bool, reason_code: str, error_message: str, capability_def: Optional[CapabilityDefinition])
    """
    raw_cap = str(capability_id or "").strip()
    canonical = CANONICAL_ALIASES.get(raw_cap.lower(), raw_cap)

    reg = get_capability_registry()
    cap = reg.get(canonical)

    if not cap:
        return (
            False,
            "UNKNOWN_CAPABILITY",
            f"Capability '{raw_cap}' (canonical: '{canonical}') is not registered in the CapabilityRegistry.",
            None,
        )

    status_str = (
        cap.lifecycle_status.value
        if hasattr(cap.lifecycle_status, "value")
        else str(cap.lifecycle_status)
    ).lower().strip()
    from engine.arc_flash_policy import arc_flash_lifecycle_status

    status_str = arc_flash_lifecycle_status(cap.capability_id, status_str)

    # 1. Enforce DISABLED Lifecycle (Always fails closed, even if feature flag is active)
    if status_str == "disabled":
        # A quarantined capability (e.g. the simplified arc flash model) carries its
        # domain-specific reason so every caller can explain the block.
        blocked_reason = str(getattr(cap, "blocked_reason", "") or "").strip()
        return (
            False,
            "CAPABILITY_DISABLED",
            f"Capability '{cap.capability_id}' is permanently marked as DISABLED and cannot be executed."
            + (f" {blocked_reason}" if blocked_reason else ""),
            cap,
        )

    # 2. Enforce UNAVAILABLE Lifecycle
    if status_str == "unavailable":
        return (
            False,
            "CAPABILITY_UNAVAILABLE",
            f"Capability '{cap.capability_id}' execution backend is currently unavailable.",
            cap,
        )

    # 3. Enforce INTERNAL Lifecycle on public ingress
    if status_str == "internal" and is_public_ingress:
        return (
            False,
            "INTERNAL_CAPABILITY",
            f"Capability '{cap.capability_id}' is an internal service capability and cannot be executed via public routes.",
            cap,
        )

    clean_user = str(user_id or "").strip()
    clean_tenant = str(tenant_id or "").strip()
    clean_role = str(user_role or "").lower().strip()

    # 4. Enforce PILOT & EXPERIMENTAL Lifecycle
    if status_str in ("pilot", "experimental"):
        # 4a. Missing or disabled Feature Flag fails closed
        if not cap.feature_flag:
            return (
                False,
                "PILOT_FEATURE_FLAG_DISABLED",
                f"PILOT_FEATURE_FLAG_DISABLED: Capability '{cap.capability_id}' is in {status_str.upper()} status without an authoritative feature flag binding.",
                cap,
            )

        if not feature_flags_mod.is_strict_feature_enabled(cap.feature_flag, default=False):
            return (
                False,
                "PILOT_FEATURE_FLAG_DISABLED",
                f"PILOT_FEATURE_FLAG_DISABLED: Capability '{cap.capability_id}' feature flag '{cap.feature_flag}' is disabled.",
                cap,
            )

        # 4b. Role check: Must be in authorized pilot roles (service_principal and unauthenticated are strictly rejected)
        if clean_role not in ("admin", "lead_engineer", "pilot_tester"):
            return (
                False,
                "AUTHORIZATION_DENIED",
                f"AUTHORIZATION_DENIED: Capability '{cap.capability_id}' is in {status_str.upper()} status and requires pilot authorization (current role: '{clean_role or 'none'}').",
                cap,
            )

        # 4c. Authoritative capability-scoped Pilot Grant verification
        has_grant, grant_msg, _ = get_pilot_store().verify_grant(
            user_id=clean_user,
            tenant_id=clean_tenant,
            capability_id=cap.capability_id,
        )
        if not has_grant:
            return (
                False,
                "PILOT_GRANT_REQUIRED",
                grant_msg,
                cap,
            )

        # 4d. Dual-control approval check if required
        if cap.approval_policy in ("maker_checker", "dual_control") and not approval_verified:
            return (
                False,
                "APPROVAL_REQUIRED",
                f"Capability '{cap.capability_id}' requires verified dual-control server-side approval: {approval_error or 'approval not verified'}",
                cap,
            )

    # 5. Enforce PRODUCTION Lifecycle Feature Flag (if declared)
    elif status_str == "production":
        if cap.feature_flag:
            if not feature_flags_mod.is_strict_feature_enabled(cap.feature_flag, default=False):
                return (
                    False,
                    "FEATURE_FLAG_DISABLED",
                    f"FEATURE_FLAG_DISABLED: Capability '{cap.capability_id}' feature flag '{cap.feature_flag}' is disabled.",
                    cap,
                )

        # Check role against authorization_policy
        if cap.authorization_policy:
            auth_policy = str(cap.authorization_policy).lower().strip()
            if not clean_role:
                return (
                    False,
                    "AUTHORIZATION_DENIED",
                    f"Missing trusted user role for capability protected by policy '{auth_policy}'",
                    cap,
                )
            if auth_policy == "admin":
                if clean_role != "admin":
                    return (
                        False,
                        "AUTHORIZATION_DENIED",
                        "Administrator privileges required for this capability",
                        cap,
                    )
            elif auth_policy in ("lead_engineer", "lead"):
                if clean_role not in ("lead_engineer", "lead", "admin", "service_principal"):
                    return (
                        False,
                        "AUTHORIZATION_DENIED",
                        f"Lead engineer role required for capability '{cap.capability_id}' (current: '{clean_role}')",
                        cap,
                    )
            elif auth_policy in ("engineer", "standard"):
                if clean_role not in ("engineer", "lead_engineer", "lead", "admin", "service_principal"):
                    return (
                        False,
                        "AUTHORIZATION_DENIED",
                        f"Engineer role required for capability '{cap.capability_id}' (current: '{clean_role}')",
                        cap,
                    )

        # Dual-control approval check if required
        if cap.approval_policy in ("maker_checker", "dual_control") and not approval_verified:
            return (
                False,
                "APPROVAL_REQUIRED",
                f"Capability '{cap.capability_id}' requires verified dual-control server-side approval: {approval_error or 'approval not verified'}",
                cap,
            )

    return True, "", "", cap

