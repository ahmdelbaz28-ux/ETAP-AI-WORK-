"""
Attribute-Based Access Control (ABAC) for AhmedETAP Platform
============================================================
Extends the existing RBAC system with fine-grained, attribute-driven policies.

Features:
- Policy engine evaluating Subject + Action + Resource + Environment → Allow/Deny
- Composable rule types: role, attribute, resource, time, IP
- Default-deny posture (explicit allow required)
- FastAPI middleware for automatic ABAC enforcement on every request
- Policy hot-reload and priority ordering

Policy Rule Types
-----------------
- Role rules      : ``role == "engineer"``
- Attribute rules : ``department == "power_systems" AND region == "MENA"``
- Resource rules  : ``resource.clearance_level <= subject.clearance_level``
- Time rules      : ``environment.time.hour >= 8 AND environment.time.hour <= 18``
- IP rules        : ``environment.ip in allowed_ranges``
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import operator
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any, Optional, Union

# Business-hours window (local time) used by ABAC policies.
# Module-level so they can be tuned without code changes.
BUSINESS_HOURS_START = 8  # 8 AM local time
BUSINESS_HOURS_END = 18  # 6 PM local time

from compat import StrEnum

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Operator mapping for declarative rule conditions
# ---------------------------------------------------------------------------

_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "in": lambda val, container: val in container,
    "not_in": lambda val, container: val not in container,
    "contains": lambda container, val: val in container,
    "matches": lambda val, pattern: bool(re.search(pattern, str(val))),
}

_METHOD_TO_CANONICAL_ACTION: dict[str, str] = {
    "GET": "read",
    "HEAD": "read",
    "OPTIONS": "read",
    "POST": "execute",
    "PUT": "update",
    "PATCH": "update",
    "DELETE": "delete",
}


def method_to_canonical_action(method: str) -> str:
    """Map HTTP method to canonical action."""
    return _METHOD_TO_CANONICAL_ACTION.get(method.upper(), "read")


_HUMAN_ONLY_PREFIXES: tuple[str, ...] = (
    "/api/v1/dual-control",
    "/api/v1/settings",
    "/api/v1/agents/health",
    "/api/v1/agents/etap-gui/safety",
    "/api/v1/agents/etap-gui/kill-switch",
    "/api/v1/agents/etap-gui/siem",
    "/api/v1/agents/etap-gui",
    "/api/v1/admin/cua/kill-switch/status",
    "/api/v1/approvals",
    "/api/v1/etap/draw",
    "/api/v1/users",
    "/api/v1/roles",
    "/api/v1/permissions",
    "/api/v1/audit",
)

ENGINEERING_API_KEY_ALLOWLIST: tuple[str, ...] = (
    "/api/v1/studies",
    "/api/v1/knowledge",
    "/api/v1/scada/live",
    "/api/v1/digital-twin/status",
    "/api/v1/benchmark",
    "/api/v1/ml/capabilities",
    "/api/v1/context/retrieve",
    "/api/v1/context/impact",
    "/api/v1/agents",
    "/api/v1/export",
    "/api/v1/exports",
    "/api/v1/reports",
    "/admin/cua/kill-switch",
    "/api/v1/admin/cua/kill-switch",
    # ── Machine observability surfaces (2026-12-24) ──
    # These READ-ONLY endpoints are the intended consumers of the Engineering
    # API key: the in-repo Operational Health Checks workflow and the owner
    # feature-flag row sync script run against them with the service key.
    # Blocking them forced the health checker to parse 401/403 error bodies as
    # metrics (silent false passes) and left the ops gate red. Human-only
    # surfaces (dual-control, settings, approvals, users, audit, kill-switch
    # status, etap-gui) remain hard-denied below; audit log review stays a
    # JWT-authenticated human surface (the health checker treats its 401/404
    # as an explicit, reported skip).
    "/metrics",
    "/prometheus/metrics",
    "/api/v1/providers/catalog",
    "/api/v1/feature-flags",
)


def is_api_key_allowed(path: str) -> bool:
    """Positive allowlist check for Engineering API Key access."""
    clean_path = str(path or "").lower().rstrip("/")
    # Hard deny any human-only / sensitive prefix
    for forbidden in _HUMAN_ONLY_PREFIXES:
        f_clean = forbidden.lower().rstrip("/")
        if clean_path == f_clean or clean_path.startswith(f_clean + "/"):
            return False

    # Check positive allowlist
    for allowed in ENGINEERING_API_KEY_ALLOWLIST:
        a_clean = allowed.lower().rstrip("/")
        if clean_path == a_clean or clean_path.startswith(a_clean + "/"):
            return True

    return False


def resolve_action(method: str, path: str = "") -> str:
    """Map HTTP method and request path to granular canonical action.

    P0 Default-Deny: Returns 'unmapped' for any route that is not explicitly
    categorized under a formal ABAC permission rule. Never falls back to 'read'.
    """
    path_lower = str(path or "").lower().rstrip("/")
    method_upper = str(method or "GET").upper()

    # 1. Studies
    if path_lower in ("/api/v1/studies/run", "/api/v1/studies/re-run") or path_lower.startswith("/api/v1/studies/run/") or path_lower.startswith("/api/v1/studies/re-run/"):
        return "study_execute"
    if path_lower == "/api/v1/studies/types" or path_lower.startswith("/api/v1/studies/types/"):
        return "read"
    if path_lower == "/api/v1/studies/status" or path_lower.startswith("/api/v1/studies/status/"):
        return "read"
    if path_lower == "/api/v1/studies" or path_lower.startswith("/api/v1/studies/"):
        return "read" if method_upper in ("GET", "HEAD") else "study_execute"

    # 2. Dual-Control
    if path_lower in ("/api/v1/dual-control/request", "/api/v1/dual-control/ws-ticket") or path_lower.startswith("/api/v1/dual-control/request/"):
        return "dual_control_create"
    if path_lower.startswith("/api/v1/dual-control/approve"):
        return "dual_control_approve"
    if path_lower.startswith("/api/v1/dual-control/reject"):
        return "dual_control_reject"
    if path_lower == "/api/v1/dual-control/pending" or path_lower.startswith("/api/v1/dual-control/pending/"):
        return "dual_control_read"
    if path_lower.startswith("/api/v1/dual-control/qr"):
        return "dual_control_qr_read"

    # 3. Settings & Credentials
    if path_lower.startswith("/api/v1/settings/keys"):
        return "read" if method_upper in ("GET", "HEAD") else "manage_api_keys"
    if path_lower == "/api/v1/settings/health" or path_lower.startswith("/api/v1/settings"):
        return "read" if method_upper in ("GET", "HEAD") else "update"

    # 4. Safety & Kill-Switch
    if path_lower in (
        "/admin/cua/kill-switch",
        "/api/v1/admin/cua/kill-switch",
        "/api/v1/admin/cua/kill-switch/status",
    ) or (
        (
            path_lower.startswith("/admin/cua/kill-switch")
            or path_lower.startswith("/api/v1/admin/cua/kill-switch")
        )
        and method_upper in ("GET", "HEAD")
    ):
        return "kill_switch_read"
    if "/safety/kill-switch/deactivate" in path_lower or "/cua/kill-switch/deactivate" in path_lower:
        return "kill_switch_deactivate"
    if "/safety/kill-switch" in path_lower or "/cua/kill-switch" in path_lower:
        return "kill_switch_activate"
    if path_lower.startswith("/api/v1/agents/etap-gui/safety"):
        return "safety_audit_read"
    if path_lower.startswith("/api/v1/agents/etap-gui/siem"):
        return "siem_read"

    # 5. Agents
    if path_lower in ("/api/v1/agents/etap-expert/chat", "/api/v1/agents/etap-gui/chat"):
        return "execute"
    if path_lower == "/api/v1/agents" or path_lower.startswith("/api/v1/agents/"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"

    # 5.5 Voice / Audio text sanitization & opt-in transcription (DEP-5)
    if path_lower == "/api/v1/audio/sanitize" and method_upper == "POST":
        return "audio_sanitize"
    if path_lower == "/api/v1/audio/transcribe/status" and method_upper in ("GET", "HEAD"):
        return "read"
    if path_lower == "/api/v1/audio/transcribe" and method_upper == "POST":
        return "audio_transcribe"

    # 5.6 Diagnostics & build parity (U-02)
    if path_lower == "/api/v1/diagnostics/ui-build" and method_upper in ("GET", "HEAD"):
        return "read"

    # 6. Telemetry, SCADA, Digital Twin, Knowledge, Context, ML
    if path_lower.startswith("/api/v1/scada"):
        return "read"
    if path_lower.startswith("/api/v1/digital-twin"):
        return "read"
    if path_lower.startswith("/api/v1/benchmark"):
        return "read"
    if path_lower.startswith("/api/v1/knowledge"):
        return "read"
    if path_lower.startswith("/api/v1/context"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"
    if path_lower.startswith("/api/v1/ml"):
        return "read"
    if path_lower.startswith("/predict") or path_lower.startswith("/api/v1/predict"):
        return "execute"

    # 7. Approvals
    if path_lower.startswith("/api/v1/approvals"):
        return "dual_control_read" if method_upper in ("GET", "HEAD") else "dual_control_approve"
    if path_lower.startswith("/api/v1/etap/draw"):
        if method_upper in ("GET", "HEAD"):
            return "dual_control_read"
        if path_lower in ("/api/v1/etap/draw/propose", "/api/v1/etap/draw/from-project"):
            return "dual_control_create"
        return "dual_control_approve"

    # 8. Reports & Exports
    if path_lower.startswith("/api/v1/export") or path_lower.startswith("/api/v1/exports") or path_lower.startswith("/api/v1/reports"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"

    # 9. Projects & Assets
    if path_lower.startswith("/api/v1/projects") or path_lower.startswith("/api/v1/assets"):
        return "read" if method_upper in ("GET", "HEAD") else "update"

    # 10. Templates & Data Import
    if (
        path_lower.startswith("/api/v1/templates")
        or path_lower.startswith("/api/v1/import")
        or path_lower.startswith("/api/v1/data-import")
        or path_lower.startswith("/api/v1/data/import")
    ):
        return "read" if method_upper in ("GET", "HEAD") else "execute"

    # 10.5 Read-only provider catalog & auxiliary status probes
    if path_lower.startswith("/api/v1/providers") and method_upper in ("GET", "HEAD"):
        return "read"
    if path_lower in ("/api/v1/etap-gui/health", "/api/v1/gis/status") and method_upper in ("GET", "HEAD"):
        return "read"

    # 11. Feature Flags & Results
    if path_lower.startswith("/api/v1/feature-flags") or path_lower.startswith("/api/v1/results"):
        return "read" if method_upper in ("GET", "HEAD") else "update"

    # 12. Chat & Streaming
    if path_lower.startswith("/api/v1/chat") or path_lower.startswith("/api/v1/ws-ticket"):
        return "execute"

    # 13. Notifications & Email
    if path_lower.startswith("/api/v1/notifications") or path_lower.startswith("/api/v1/email"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"

    # 14. CAD/BIM Engine
    if path_lower.startswith("/api/v1/cad-bim"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"

    # 15. Routes the UI calls that had no rule (owner decision 2027-01-02, item 2). Each rule is
    # explicit and grants the least action the handler needs; the handlers keep their own
    # permission and tenant checks. Routes that must stay closed are in EXPLICITLY_BLOCKED_ROUTES.
    # Equipment library: items are tenant-scoped in api/equipment.py; the category catalog is
    # platform-wide (read only here; changing it is an administrator action).
    if path_lower == "/api/v1/equipment" or path_lower.startswith("/api/v1/equipment/"):
        if path_lower.startswith("/api/v1/equipment/categories"):
            return "read" if method_upper in ("GET", "HEAD") else "platform_config_manage"
        if path_lower.startswith("/api/v1/equipment/zip-generators"):
            return "read" if method_upper in ("GET", "HEAD") else "update"
        return "read" if method_upper in ("GET", "HEAD") else "update"
    # System model validation, GNN and RAG queries compute and store nothing of other tenants.
    if path_lower == "/api/v1/system/validate" or path_lower.startswith("/api/v1/gnn") or path_lower.startswith("/api/v1/rag"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"
    # The copilot model cascade is platform configuration: everyone may read it, only an
    # administrator may change it.
    if path_lower == "/api/v1/copilot/config" or path_lower.startswith("/api/v1/copilot/config/"):
        return "read" if method_upper in ("GET", "HEAD") else "platform_config_manage"
    # Storage metrics, retention and purge act on the caller's tenant folder and need the
    # storage:manage permission in the handler; the ABAC action is administrator-only.
    if path_lower == "/api/v1/storage" or path_lower.startswith("/api/v1/storage/"):
        return "storage_manage"
    # Desktop connector health has no tenant data; a connection test is an execution.
    if path_lower.startswith("/api/v1/connectors/autodesk"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"
    # Per-session auto-run switch: the handler binds it to (tenant, owner, session).
    if path_lower == "/api/v1/session/auto-approve":
        return "read" if method_upper in ("GET", "HEAD") else "execute"
    # The security audit log API scopes every entry to the caller (api/audit_logs.py).
    if path_lower.startswith("/api/v1/security/audit-logs"):
        return "read" if method_upper in ("GET", "HEAD") else "unmapped"
    # Component library: approved components are a public catalog, pending ones are scoped to
    # the caller's tenant in api/components.py; contributing, verifying, rejecting and importing
    # are writes.
    if path_lower == "/api/v1/components" or path_lower.startswith("/api/v1/components/"):
        return "read" if method_upper in ("GET", "HEAD") else "update"
    # Pilot entitlement grants are issued and revoked by administrators only (the handler
    # requires the admin role too); a grant is the server-side authority a pilot study needs.
    if path_lower == "/api/v1/pilot-grants" or path_lower.startswith("/api/v1/pilot-grants/"):
        return "pilot_grant_manage"
    # CAD SimReady conversion computes and stores nothing of other tenants.
    if path_lower.startswith("/api/v1/cad-simready"):
        return "read" if method_upper in ("GET", "HEAD") else "execute"

    # Any route not explicitly mapped -> UNMAPPED (Default Deny)
    return "unmapped"


#: Routes the UI calls that must stay closed, with the reason. They resolve to "unmapped"
#: (default deny) like any unknown route; the CI test ``tests/test_abac_ui_routes_classified.py``
#: accepts them only because they are listed here with a reason.
EXPLICITLY_BLOCKED_ROUTES: dict[str, str] = {
    "/api/v1/audit": (
        "No such API route: the security audit log API is /api/v1/security/audit-logs. The UI "
        "still calls /api/v1/audit (docs/BACKLOG.md)."
    ),
    "/api/v1/guards": (
        "No such API route: /api/v1/guards/review and /api/v1/guards/info do not exist in the "
        "API (docs/BACKLOG.md)."
    ),
}

#: Public prefixes of the ABAC middleware (security/wiring.py): no ABAC rule applies to them.
PUBLIC_ROUTE_PREFIXES: tuple[str, ...] = (
    "/api/v1/auth",
    "/api/v1/csrf",
    "/api/v1/info",
    "/api/v1/version",
)


def classify_route(method: str, path: str) -> tuple[str, Optional[str]]:
    """Classify a route the UI calls: ``("public", prefix)``, ``("blocked", reason)``,
    ``("mapped", action)`` or ``("unmapped", None)``. Unknown routes stay unmapped (default deny)."""
    path_lower = str(path or "").lower().rstrip("/")
    for blocked, reason in EXPLICITLY_BLOCKED_ROUTES.items():
        if path_lower == blocked or path_lower.startswith(blocked + "/"):
            return "blocked", reason
    for prefix in PUBLIC_ROUTE_PREFIXES:
        if path_lower == prefix or path_lower.startswith(prefix + "/"):
            return "public", prefix
    action = resolve_action(method, path)
    if action == "unmapped":
        return "unmapped", None
    return "mapped", action


# ---------------------------------------------------------------------------
# Rule definitions
# ---------------------------------------------------------------------------


class RuleType(StrEnum):
    """Supported ABAC rule types."""

    ROLE = "role"
    ATTRIBUTE = "attribute"
    RESOURCE = "resource"
    TIME = "time"
    IP = "ip"


@dataclass
class ABACRule:
    """A single ABAC rule.

    Parameters
    ----------
    rule_type : RuleType
        Category of the rule (role, attribute, resource, time, ip).
    field_path : str
        Dot-separated path to the attribute on the relevant context
        (e.g. ``"role"``, ``"department"``, ``"resource.clearance_level"``).
    operator : str
        Comparison operator string (see ``_OPS``).
    value : Any
        Right-hand-side value to compare against.
    description : str
        Human-readable description of the rule.
    """

    rule_type: RuleType
    field_path: str
    operator: str
    value: Any
    description: str = ""


@dataclass
class ABACPolicy:
    """An ordered collection of ABAC rules that together describe when access
    is **allowed**.

    All rules in a policy must evaluate to *True* for the policy to grant
    access (logical AND).  If *any* policy matches, the request is allowed
    (logical OR across policies).

    Parameters
    ----------
    name : str
        Human-readable policy name.
    rules : list[ABACRule]
        Ordered list of rules (all must pass).
    priority : int
        Higher-priority policies are evaluated first.  Default 0.
    effect : str
        ``"allow"`` or ``"deny"``.  Deny policies override allows.
    description : str
        Human-readable policy description.
    """

    name: str
    rules: list[ABACRule] = field(default_factory=list)
    priority: int = 0
    effect: str = "allow"
    description: str = ""


# ---------------------------------------------------------------------------
# Helper: resolve a dot-separated path on a nested dict
# ---------------------------------------------------------------------------


def _resolve_path(context: dict[str, Any], path: str) -> Any:
    """Walk *path* (e.g. ``"resource.clearance_level"``) on *context*.

    Returns ``None`` if any segment is missing.
    """
    current: Any = context
    for part in path.split("."):
        current = current.get(part) if isinstance(current, dict) else getattr(current, part, None)
        if current is None:
            return None
    return current


# ---------------------------------------------------------------------------
# ABAC Policy Engine
# ---------------------------------------------------------------------------


class ABACPolicyEngine:
    """Attribute-Based Access Control policy engine.

    Evaluates requests against an ordered list of :class:`ABACPolicy` objects.
    The decision algorithm:

    1. Sort policies by descending *priority*.
    2. For each policy, evaluate every rule (AND within a policy).
    3. If a **deny** policy matches → DENY immediately.
    4. If an **allow** policy matches → ALLOW.
    5. If no policy matches → DENY (default-deny).
    """

    def __init__(self, policies: list[ABACPolicy] | None = None) -> None:
        self._policies: list[ABACPolicy] = policies or []

    # -- policy management ---------------------------------------------------

    def add_policy(self, policy: Union[ABACPolicy, list][ABACPolicy]) -> None:
        """Add one or more policies to the engine.

        If a list is passed (e.g. the return value of
        :func:`make_business_hours_policy`), each policy in the list is
        flattened into the engine individually. This prevents the bug where
        ``engine.add_policy(make_business_hours_policy(...))`` would store the
        whole list as a single element of ``_policies`` and then crash with
        ``AttributeError: 'list' object has no attribute 'priority'`` when
        sorting.
        """
        # Flatten: accept either a single ABACPolicy or a list of them.
        if isinstance(policy, list):
            for p in policy:
                self.add_policy(p)
            return

        self._policies.append(policy)
        self._policies.sort(key=lambda p: p.priority, reverse=True)
        logger.info(
            "ABAC policy added: %s (priority=%d, effect=%s)",
            policy.name,
            policy.priority,
            policy.effect,
        )

    def remove_policy(self, name: str) -> bool:
        """Remove a policy by name.  Returns ``True`` if found & removed."""
        before = len(self._policies)
        self._policies = [p for p in self._policies if p.name != name]
        removed = len(self._policies) < before
        if removed:
            logger.info("ABAC policy removed: %s", name)
        return removed

    def list_policies(self) -> list[str]:
        """Return names of all registered policies in priority order."""
        return [p.name for p in self._policies]

    # -- rule evaluation -----------------------------------------------------

    @staticmethod
    def _evaluate_rule(  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
        rule: ABACRule,
        subject: dict,
        action: str,
        resource: dict,
        environment: dict,
    ) -> bool:
        """Evaluate a single rule against the request context.

        The *field_path* is resolved against the appropriate context bucket
        depending on *rule_type*.
        """
        # Select the context dict based on rule type
        if rule.rule_type == RuleType.ROLE:
            context: dict[str, Any] = {**subject, "role": subject.get("role", "")}
        elif rule.rule_type == RuleType.ATTRIBUTE:
            # Server-derived action ALWAYS overrides subject claims to prevent claim spoofing
            context = {**subject, "action": action}
        elif rule.rule_type == RuleType.RESOURCE:
            context = {"resource": resource, **resource}
        elif rule.rule_type == RuleType.TIME or rule.rule_type == RuleType.IP:
            context = environment
        else:
            logger.warning("Unknown ABAC rule type: %s", rule.rule_type)
            return False

        actual = _resolve_path(context, rule.field_path)
        if actual is None:
            return False

        # Resolve template values like ${subject.clearance_level}
        resolved_value = rule.value
        if (
            isinstance(resolved_value, str)
            and resolved_value.startswith("${")
            and resolved_value.endswith("}")
        ):
            template_path = resolved_value[2:-1]  # Strip ${ and }
            if template_path.startswith("subject."):
                resolved_value = _resolve_path(subject, template_path[len("subject.") :])
            elif template_path.startswith("resource."):
                resolved_value = _resolve_path(resource, template_path[len("resource.") :])
            elif template_path.startswith("environment."):
                resolved_value = _resolve_path(environment, template_path[len("environment.") :])
            if resolved_value is None:
                return False

        # Canonical action matching enhancements
        if rule.field_path == "action" and rule.operator == "in" and isinstance(resolved_value, (list, tuple, set)):
            if actual in resolved_value:
                return True
            if actual == "execute" and ("create" in resolved_value or "run_study" in resolved_value):
                return True
            if actual == "create" and ("execute" in resolved_value or "run_study" in resolved_value):
                return True
            return actual == "read" and any(k in resolved_value for k in ("view", "get", "list"))

        op_fn = _OPS.get(rule.operator)
        if op_fn is None:
            logger.warning("Unknown ABAC operator: %s", rule.operator)
            return False

        try:
            return op_fn(actual, resolved_value)
        except (TypeError, ValueError) as exc:
            logger.debug("ABAC rule evaluation error: %s", exc)
            return False

    def _evaluate_policy(
        self,
        policy: ABACPolicy,
        subject: dict,
        action: str,
        resource: dict,
        environment: dict,
    ) -> bool:
        """Evaluate all rules in a policy (logical AND)."""
        if not policy.rules:
            # Empty policy with no rules is treated as not matching
            return False
        for rule in policy.rules:
            if not self._evaluate_rule(rule, subject, action, resource, environment):
                logger.debug(
                    "Policy '%s' blocked by rule: %s %s %s",
                    policy.name,
                    rule.field_path,
                    rule.operator,
                    rule.value,
                )
                return False
        return True

    # -- main decision -------------------------------------------------------

    def evaluate(
        self,
        subject: dict,
        action: str,
        resource: dict,
        environment: dict,
    ) -> bool:
        """Evaluate ABAC policy: Subject + Action + Resource + Environment → Allow/Deny.

        Parameters
        ----------
        subject : dict
            Attributes of the requesting entity (user).  Must include at least
            ``"role"``.  May include ``"department"``, ``"region"``,
            ``"clearance_level"``, etc.
        action : str
            The action being attempted (e.g. ``"run_study"``).
        resource : dict
            Attributes of the target resource (e.g.
            ``{"clearance_level": 3, "owner": "power_systems"}``).
        environment : dict
            Environmental context.  Expected keys:
            ``"time"`` (a :class:`datetime`), ``"ip"`` (str), and any
            additional contextual attributes.

        Returns
        -------
        bool
            ``True`` if access is allowed, ``False`` if denied.
        """
        # Ensure environment has sensible defaults
        env = dict(environment)
        if "time" not in env:
            env["time"] = datetime.now(UTC)

        # Normalise time into convenient attributes if a datetime is given
        if isinstance(env.get("time"), datetime):
            t: datetime = env["time"]
            env.setdefault("hour", t.hour)
            env.setdefault("day_of_week", t.weekday())
            env.setdefault(
                "is_business_hours", BUSINESS_HOURS_START <= t.hour <= BUSINESS_HOURS_END
            )

        # Evaluate policies in priority order
        allow_matched = False
        for policy in self._policies:
            if not self._evaluate_policy(policy, subject, action, resource, env):
                continue

            # Policy matched — apply effect
            if policy.effect == "deny":
                logger.warning(
                    "ABAC DENY by policy '%s' for subject=%s action=%s",
                    policy.name,
                    subject.get("role"),
                    action,
                )
                return False  # explicit deny is final

            if policy.effect == "allow":
                allow_matched = True
                logger.debug(
                    "ABAC ALLOW by policy '%s' for subject=%s action=%s",
                    policy.name,
                    subject.get("role"),
                    action,
                )

        if allow_matched:
            return True

        # Default: DENY all unless explicitly allowed
        logger.info(
            "ABAC default DENY for subject=%s action=%s (no matching allow policy)",
            subject.get("role"),
            action,
        )
        return False


# ---------------------------------------------------------------------------
# IP range helper
# ---------------------------------------------------------------------------


def ip_in_ranges(ip_str: str, allowed_ranges: Sequence[str]) -> bool:
    """Check whether *ip_str* falls within any of the CIDR *allowed_ranges*.

    Parameters
    ----------
    ip_str : str
        The IP address to check (e.g. ``"10.0.1.5"``).
    allowed_ranges : sequence of str
        CIDR notation ranges (e.g. ``["10.0.0.0/8", "192.168.0.0/16"]``).

    Returns
    -------
    bool
    """
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for cidr in allowed_ranges:
        try:
            if addr in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


# ---------------------------------------------------------------------------
# FastAPI Middleware
# ---------------------------------------------------------------------------

try:
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    _HAS_STARLETTE = True
except ImportError:
    _HAS_STARLETTE = False


if _HAS_STARLETTE:

    class ABACMiddleware:
        """FastAPI / Starlette middleware for ABAC enforcement.

        Extracts subject attributes from JWT claims, builds the
        action/resource/environment context, and delegates to
        :class:`ABACPolicyEngine`.  Requests that fail evaluation receive
        a ``403 Forbidden`` response.

        Implemented as pure ASGI middleware (not ``BaseHTTPMiddleware``)
        so StreamingResponse/SSE bodies (chat P4b) are never routed
        through BaseHTTPMiddleware's anyio memory stream.

        Parameters
        ----------
        policies : list[ABACPolicy]
            Policies to load into the engine.
        jwt_decode_fn : callable, optional
            Async callable that accepts a token string and returns a dict of
            claims.  If not provided, the middleware expects the
            ``Authorization: Bearer <token>`` header and uses the
            :mod:`jwt` library with ``JWT_SECRET_KEY`` from the environment.
        public_paths : list[str], optional
            Path prefixes that bypass ABAC checks (e.g. ``["/health", "/docs"]``).
        """

        def __init__(
            self,
            app: Any,
            policies: list[ABACPolicy] | None = None,
            jwt_decode_fn: Callable[..., Any] | None = None,
            public_paths: list[str] | None = None,
        ) -> None:
            self.app = app
            if policies is not None:
                self.engine = ABACPolicyEngine(policies)
            else:
                self.engine = create_default_etap_abac_engine()
            self._jwt_decode_fn = jwt_decode_fn
            if public_paths:
                self._public_paths = list(public_paths)
            else:
                from api.environment import is_production_environment

                base_paths = [
                    "/",
                    "/health",
                    "/healthz",
                    "/ready",
                    "/readyz",
                    "/version",
                    "/api/health",
                    "/api/v1/version",
                    "/api/v1/info",
                    "/api/v1/csrf",
                    "/api/v1/csrf/token",
                    "/api/v1/auth",
                    "/api/v1/email/webhooks",
                    "/api/v1/webhooks",
                    "/assets",
                    "/static",
                    "/favicon",
                    # Launch-audit R16 (cosmetic): exact static FILE paths at the
                    # UI root (see security/wiring.py for rationale). Exact
                    # paths only — the bounded matcher requires an exact match
                    # or a "/prefix/..." subtree, so these never open siblings.
                    "/favicon.ico",
                    "/favicon.svg",
                    "/apple-touch-icon.png",
                    "/ahmed_etap_logo.png",
                    "/icons.svg",
                    "/logo.svg",
                    "/vite.svg",
                    "/manifest.webmanifest",
                    "/robots.txt",
                    "/docs",
                    "/redoc",
                    "/openapi.json",
                    "/api/v1/docs",
                    "/api/v1/redoc",
                    "/api/v1/openapi.json",
                    "/login",
                    "/register",
                    "/reset-password",
                    "/forgot-password",
                    "/dashboard",
                    "/studies",
                    "/admin",
                    "/advanced",
                    "/assistant",
                    "/chat",
                    "/reports",
                    "/settings",
                    "/grid-editor",
                    "/projects",
                    "/etap",
                    "/gis",
                    "/scada",
                    "/digital-twin",
                    "/logs",
                    "/diagnostics",
                    "/data-import",
                    "/data-export",
                    "/templates",
                    "/component-library",
                    "/asset-library",
                ]
                if not is_production_environment():
                    base_paths.extend([
                        "/metrics",
                        "/prometheus",
                        "/prometheus/metrics",
                    ])
                self._public_paths = base_paths

        def add_policy(self, policy: ABACPolicy) -> None:
            """Add a policy at runtime."""
            self.engine.add_policy(policy)

        async def _decode_jwt(self, token: str) -> dict[str, Any]:
            """Decode a JWT token into claims dict."""
            if self._jwt_decode_fn is not None:
                return await self._jwt_decode_fn(token)

            import os

            secret = os.environ.get("JWT_SECRET_KEY", "")
            if not secret:
                try:
                    from api.dependencies import JWT_SECRET_KEY

                    secret = JWT_SECRET_KEY
                except Exception:
                    pass
            if not secret:
                logger.warning("JWT_SECRET_KEY not set; ABAC middleware cannot validate tokens")
                return {}
            try:
                from api.dependencies import _decode_jwt

                payload = _decode_jwt(token, secret=secret, algorithms=["HS256"])
                return payload
            except Exception:
                return {}

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            """Intercept each request and enforce ABAC."""
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return
            request = Request(scope)
            client_ip = request.client.host if request.client else "0.0.0.0"

            # Skip public paths, test mode (AUTH_DISABLED), or requests with valid X-API-Key
            path = scope.get("path") or request.url.path
            is_internal_service_path = any(
                path == prefix or path.startswith(prefix.rstrip("/") + "/")
                for prefix in (
                    "/predict",
                    "/api/v1/predict",
                )
            )

            def _is_bounded_public_path(p: str, allowed_paths: list[str]) -> bool:
                if p == "/":
                    return True
                for prefix in allowed_paths:
                    if prefix == "/":
                        continue
                    clean = prefix.rstrip("/")
                    if p == clean or p.startswith(clean + "/"):
                        return True
                return False

            is_public = _is_bounded_public_path(path, self._public_paths)
            incoming_api_key = request.headers.get("x-api-key") or request.headers.get("X-API-Key")
            incoming_internal_key = (
                request.headers.get("x-internal-service-key") or request.headers.get("X-Internal-Service-Key")
            )
            expected_api_key = os.environ.get("ENGINEERING_SERVICE_API_KEY", "") or os.environ.get(
                "HF_API_KEY", ""
            )
            expected_internal_key = os.environ.get("INTERNAL_SERVICE_KEY", "").strip()

            has_valid_api_key = bool(
                incoming_api_key
                and expected_api_key
                and not is_internal_service_path
                and hmac.compare_digest(incoming_api_key.strip(), expected_api_key.strip())
            )

            has_valid_internal_key = bool(
                incoming_internal_key
                and expected_internal_key
                and is_internal_service_path
                and hmac.compare_digest(incoming_internal_key.strip(), expected_internal_key)
            )

            from api.environment import auth_disabled_allowed

            if is_internal_service_path:
                if has_valid_internal_key:
                    await self.app(scope, receive, send)
                    return
                if auth_disabled_allowed():
                    await self.app(scope, receive, send)
                    return
                if not expected_internal_key and path.startswith("/api/v1/predict/"):
                    response = JSONResponse(
                        status_code=503,
                        content={"detail": "INTERNAL_SERVICE_KEY_UNCONFIGURED: Dedicated internal service key is not configured."},
                    )
                    await response(scope, receive, send)
                    return
                response = JSONResponse(
                    status_code=401,
                    content={"detail": "Authorization failed: INVALID_INTERNAL_CREDENTIALS: Dedicated internal service key required."},
                )
                await response(scope, receive, send)
                return

            if auth_disabled_allowed() or is_public:
                await self.app(scope, receive, send)
                return

            if has_valid_api_key:
                if is_api_key_allowed(path):
                    await self.app(scope, receive, send)
                    return
                logger.warning(
                    "API key restricted: path=%s forbidden for engineering API key",
                    path,
                )
                response = JSONResponse(
                    status_code=403,
                    content={
                        "detail": "API_KEY_ACCESS_RESTRICTED: Engineering API keys are restricted to authorized computational endpoints. Human authentication required.",
                        "error_code": "API_KEY_RESTRICTED",
                        "path": path,
                    },
                )
                await response(scope, receive, send)
                return

            # Extract subject from JWT
            auth_header = request.headers.get("Authorization", "")
            if not auth_header.startswith("Bearer "):
                response = JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid Authorization header"},
                )
                await response(scope, receive, send)
                return

            token = auth_header[7:]
            claims = await self._decode_jwt(token)
            if not claims:
                response = JSONResponse(
                    status_code=401,
                    content={"detail": "Invalid or expired token"},
                )
                await response(scope, receive, send)
                return

            # Build ABAC context
            subject: dict[str, Any] = {
                "user_id": claims.get("user_id", ""),
                "role": claims.get("role", "guest"),
                "department": claims.get("department", ""),
                "region": claims.get("region", ""),
                "clearance_level": claims.get("clearance_level", 0),
            }

            # Derive canonical action from HTTP method and path (default-deny for unmapped routes)
            action = resolve_action(request.method, path)
            if action == "unmapped":
                logger.warning(
                    "Unmapped route denied by ABAC: method=%s path=%s ip=%s",
                    request.method,
                    path,
                    client_ip,
                )
                response = JSONResponse(
                    status_code=403,
                    content={
                        "detail": "UNMAPPED_ROUTE_ACCESS_DENIED: Route is not subject to an explicit permission rule",
                        "error_code": "UNMAPPED_ROUTE_ACCESS_DENIED",
                        "path": path,
                        "method": request.method,
                    },
                )
                await response(scope, receive, send)
                return

            # Resource: query params + path info
            resource: dict[str, Any] = {
                "path": path,
                "method": request.method,
                "clearance_level": 0,  # default; override per-route as needed
            }

            # Environment
            client_ip = request.client.host if request.client else "0.0.0.0"
            environment: dict[str, Any] = {
                "time": datetime.now(UTC),
                "ip": client_ip,
                "source": "abac_middleware",
            }

            allowed = self.engine.evaluate(subject, action, resource, environment)
            if not allowed:
                logger.warning(
                    "ABAC denied: subject=%s action=%s ip=%s",
                    subject.get("role"),
                    action,
                    client_ip,
                )
                content: dict[str, Any] = {"detail": "Access denied by ABAC policy"}
                if subject.get("role") == "viewer":
                    # Owner round 2027-01-01 (item 1): a viewer is read-only by
                    # design; say so, and what unlocks the request, instead of a
                    # bare 403 the user cannot act on.
                    content = {
                        "detail": "Access denied by ABAC policy: viewer role is read-only",
                        "code": "VIEWER_READ_ONLY",
                        "required_role": "engineer",
                        "message": (
                            "Your account has the viewer role (read-only). Chat, study "
                            "execution and writing data need the engineer role — ask a "
                            "platform administrator to upgrade your account."
                        ),
                        "message_ar": (
                            "حسابك بدور viewer (قراءة فقط). الدردشة وتشغيل الدراسات وكتابة "
                            "البيانات تتطلب دور engineer — اطلب من مسؤول المنصة ترقية حسابك."
                        ),
                    }
                response = JSONResponse(status_code=403, content=content)
                await response(scope, receive, send)
                return

            await self.app(scope, receive, send)

else:
    # Stub when Starlette/FastAPI is not installed
    class ABACMiddleware:  # type: ignore[no-redef]
        """Placeholder when Starlette is not available."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            logger.warning("ABACMiddleware requires Starlette/FastAPI; install starlette to enable")


# ---------------------------------------------------------------------------
# Policy builder helpers
# ---------------------------------------------------------------------------


def make_role_policy(
    name: str,
    allowed_roles: list[str],
    actions: list[str] | None = None,
    priority: int = 10,
) -> ABACPolicy:
    """Create a policy that allows subjects with a role in *allowed_roles*.

    Parameters
    ----------
    name : str
        Policy name.
    allowed_roles : list[str]
        Roles that are permitted.
    actions : list[str], optional
        If given, only these actions are allowed.  If ``None``, all actions
        are considered.
    priority : int
        Policy priority (default 10).

    Returns
    -------
    ABACPolicy
    """
    rules: list[ABACRule] = [
        ABACRule(
            rule_type=RuleType.ROLE,
            field_path="role",
            operator="in",
            value=allowed_roles,
            description=f"Role must be one of {allowed_roles}",
        ),
    ]
    if actions is not None:
        rules.append(
            ABACRule(
                rule_type=RuleType.ATTRIBUTE,
                field_path="action",
                operator="in",
                value=list(actions),
                description=f"Action must be one of {actions}" if actions else "No actions allowed",
            ),
        )
    return ABACPolicy(name=name, rules=rules, priority=priority, effect="allow")


def make_business_hours_policy(
    name: str = "business_hours_only",
    start_hour: int = 8,
    end_hour: int = 18,
    priority: int = 5,
) -> list[ABACPolicy]:
    """Create deny policies that block access outside business hours.

    Parameters
    ----------
    name : str
        Policy name prefix.
    start_hour : int
        Start of allowed window (24-h, inclusive).
    end_hour : int
        End of allowed window (24-h, inclusive).
    priority : int
        Policy priority (default 5).

    Returns
    -------
    list[ABACPolicy]
        Two **deny** policies: one for before start_hour, one for after end_hour.
    """
    return [
        ABACPolicy(
            name=f"{name}_before",
            rules=[
                ABACRule(
                    rule_type=RuleType.TIME,
                    field_path="hour",
                    operator="<",
                    value=start_hour,
                    description=f"Before business hours (hour < {start_hour})",
                ),
            ],
            priority=priority,
            effect="deny",
            description=f"Deny access before {start_hour}:00",
        ),
        ABACPolicy(
            name=f"{name}_after",
            rules=[
                ABACRule(
                    rule_type=RuleType.TIME,
                    field_path="hour",
                    operator=">",
                    value=end_hour,
                    description=f"After business hours (hour > {end_hour})",
                ),
            ],
            priority=priority,
            effect="deny",
            description=f"Deny access after {end_hour}:00",
        ),
    ]


def make_ip_allowlist_policy(
    name: str,
    allowed_cidrs: list[str],
    priority: int = 20,
) -> ABACPolicy:
    """Create an allow policy restricted to IP CIDR ranges.

    Parameters
    ----------
    name : str
        Policy name.
    allowed_cidrs : list[str]
        CIDR ranges (e.g. ``["10.0.0.0/8"]``).
    priority : int
        Policy priority (default 20).

    Returns
    -------
    ABACPolicy
    """
    return ABACPolicy(
        name=name,
        rules=[
            ABACRule(
                rule_type=RuleType.IP,
                field_path="ip",
                operator="in",
                value=allowed_cidrs,
                description=f"IP must be in {allowed_cidrs}",
            ),
        ],
        priority=priority,
        effect="allow",
        description=f"Allow from IP ranges: {allowed_cidrs}",
    )


def make_clearance_policy(
    name: str = "clearance_check",
    priority: int = 15,
) -> ABACPolicy:
    """Create an allow policy requiring ``resource.clearance_level <= subject.clearance_level``.

    Parameters
    ----------
    name : str
        Policy name.
    priority : int
        Policy priority (default 15).

    Returns
    -------
    ABACPolicy
    """
    return ABACPolicy(
        name=name,
        rules=[
            ABACRule(
                rule_type=RuleType.RESOURCE,
                field_path="clearance_level",
                operator="<=",
                value="${subject.clearance_level}",
                description="Subject clearance must be >= resource clearance",
            ),
        ],
        priority=priority,
        effect="allow",
        description="Resource clearance level check",
    )


# ---------------------------------------------------------------------------
# Convenience: engine with ETAP default policies
# ---------------------------------------------------------------------------


def create_default_etap_abac_engine() -> ABACPolicyEngine:
    # RFC1918 private address ranges used for internal-network allowlisting.
    # NOSONAR
    _PRIVATE_NETWORK_CIDRS = (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
    )  # NOSONAR
    """Create an :class:`ABACPolicyEngine` pre-loaded with ETAP platform defaults.

    Default policies:

    1. **admin_full_access** — admins can do everything (priority 100).
    2. **engineer_studies** — engineers may run studies (priority 50).
    3. **analyst_read** — analysts may read data (priority 50).
    4. **viewer_read** — viewers may read data (priority 40).
    5. **internal_network** — allow from internal IP ranges (priority 30).
    6. **business_hours_deny** — deny outside 08:00–18:00 (priority 5).

    Returns
    -------
    ABACPolicyEngine
    """
    engine = ABACPolicyEngine()

    # Admin full access
    engine.add_policy(
        make_role_policy(
            name="admin_full_access",
            allowed_roles=["admin"],
            priority=100,
        ),
    )

    # Engineer access
    engine.add_policy(
        make_role_policy(
            name="engineer_engineering_access",
            allowed_roles=["engineer"],
            actions=[
                "read",
                "view",
                "get",
                "list",
                "execute",
                "update",
                "study_execute",
                "dual_control_create",
                "dual_control_approve",
                "dual_control_reject",
                "dual_control_read",
                "dual_control_qr_read",
                "audio_sanitize",
                "audio_transcribe",
            ],
            priority=50,
        ),
    )

    # Operator access
    engine.add_policy(
        make_role_policy(
            name="operator_access",
            allowed_roles=["operator"],
            actions=[
                "read",
                "view",
                "get",
                "list",
                "execute",
                "update",
                "study_execute",
                "dual_control_create",
                "kill_switch_read",
                "kill_switch_activate",
                "kill_switch_deactivate",
                "audio_sanitize",
                "audio_transcribe",
            ],
            priority=50,
        ),
    )

    # Checker access
    engine.add_policy(
        make_role_policy(
            name="checker_access",
            allowed_roles=["checker"],
            actions=[
                "read",
                "view",
                "get",
                "list",
                "dual_control_approve",
                "dual_control_reject",
                "dual_control_read",
                "dual_control_qr_read",
                "audio_sanitize",
                "audio_transcribe",
            ],
            priority=50,
        ),
    )

    # Safety officer access
    engine.add_policy(
        make_role_policy(
            name="safety_officer_access",
            allowed_roles=["safety_officer"],
            actions=[
                "read",
                "view",
                "get",
                "list",
                "kill_switch_read",
                "kill_switch_activate",
                "kill_switch_deactivate",
                "safety_audit_read",
                "siem_read",
                "audio_sanitize",
                "audio_transcribe",
            ],
            priority=50,
        ),
    )

    # Auditor access
    engine.add_policy(
        make_role_policy(
            name="auditor_access",
            allowed_roles=["auditor"],
            actions=[
                "read",
                "view",
                "get",
                "list",
                "safety_audit_read",
                "siem_read",
                "audio_sanitize",
                "audio_transcribe",
            ],
            priority=50,
        ),
    )

    # Analyst read and analysis access
    engine.add_policy(
        make_role_policy(
            name="analyst_access",
            allowed_roles=["analyst"],
            actions=["read", "view", "get", "list", "audio_sanitize", "audio_transcribe"],
            priority=50,
        ),
    )

    # Viewer read
    engine.add_policy(
        make_role_policy(
            name="viewer_read",
            allowed_roles=["viewer"],
            actions=["read", "view", "get", "list", "audio_sanitize", "audio_transcribe"],
            priority=40,
        ),
    )

    # Internal network allow (only in non-hardened environments or when explicitly configured)
    from api.environment import is_production_environment

    if not is_production_environment() and os.environ.get("ABAC_ENABLE_INTERNAL_NETWORK_ALLOW", "false").lower() in ("true", "1", "yes"):
        engine.add_policy(
            make_ip_allowlist_policy(
                name="internal_network",
                allowed_cidrs=list(
                    _PRIVATE_NETWORK_CIDRS
                ),  # NOSONAR S1313: RFC1918 ranges (10/8, 172.16/12, 192.168/16); not user-facing
                priority=30,
            ),
        )

    # Business hours deny (opt-in via env var so 24/7 cloud services and CI are not blocked)
    if os.environ.get("ABAC_ENFORCE_BUSINESS_HOURS", "false").lower() in ("true", "1", "yes"):
        for policy in make_business_hours_policy(
            name="business_hours_deny",
            start_hour=8,
            end_hour=18,
            priority=5,
        ):
            engine.add_policy(policy)

    return engine
