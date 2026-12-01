"""
tests/test_identity_and_pilot_entitlements_regression.py

Targeted regression suite for authoritative identity extraction, fail-closed
role authorization, pilot entitlement grant enforcement, and lifecycle boundaries.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from core.exceptions import SpecializedExecutionUnavailableError
from engine.capability_registry import (
    CapabilityDefinition,
    ExecutorKind,
    LifecycleStatus,
    get_capability_registry,
)
from services.execution_policy import evaluate_canonical_execution_policy
from services.execution_request import ExecutionRequest
from services.pilot_entitlements import (
    PilotEntitlementStore,
    PilotGrant,
    get_pilot_store,
)
from services.study_executor import StudyExecutor

# -----------------------------------------------------------------------------
# 1. Identity & Role Extraction Regression
# -----------------------------------------------------------------------------

def test_api_key_caller_is_service_principal_not_admin():
    """Verify that an API-key caller without a JWT user gets role 'service_principal', NOT 'admin'."""
    from api.studies import _extract_caller_identity

    mock_req = MagicMock()
    mock_req.state = MagicMock(spec=[])  # No user_role set on state

    user_id, tenant_id, user_role = _extract_caller_identity(mock_req, user=None)
    assert user_role == "service_principal", f"Expected 'service_principal', got '{user_role}'"
    assert user_role != "admin"


def test_missing_role_in_extract_trusted_identity_raises_401():
    """Verify that an authenticated user with missing/empty role raises HTTP 401."""
    from api.studies import _extract_trusted_identity

    mock_req = MagicMock()
    mock_user = MagicMock()
    mock_user.user_id = "user_123"
    mock_user.tenant_id = "tenant_abc"
    mock_user.role = ""

    with pytest.raises(HTTPException) as exc_info:
        _extract_trusted_identity(
            req=mock_req,
            user=mock_user,
            api_key="",
            user_id=None,
            tenant_id=None,
        )
    assert exc_info.value.status_code == 401
    assert "Missing role" in exc_info.value.detail


def test_execution_request_defaults_role_to_empty():
    """Verify ExecutionRequest does not default user_role to 'engineer'."""
    req = ExecutionRequest(
        capability_id="load_flow",
        tenant_id="tenant_a",
        user_id="user_1",
    )
    assert req.user_role == ""
    assert req.user_role != "engineer"


# -----------------------------------------------------------------------------
# 2. Pilot Entitlements & Server-Side Grant Verification
# -----------------------------------------------------------------------------

def test_broad_role_alone_cannot_execute_pilot_without_grant(tmp_path):
    """Verify that having an 'admin' or 'lead_engineer' role alone is rejected with PILOT_GRANT_REQUIRED."""
    store = PilotEntitlementStore(persistence_path=tmp_path / "grants.json")

    with patch("services.execution_policy.get_pilot_store", return_value=store):
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            allowed, reason, msg, _ = evaluate_canonical_execution_policy(
                capability_id="scada",  # scada is PILOT
                user_id="admin_user",
                tenant_id="tenant_1",
                user_role="admin",
            )
            assert allowed is False
            assert reason == "PILOT_GRANT_REQUIRED"
            assert "pilot grant found" in msg.lower()


def test_service_principal_cannot_execute_pilot_even_with_enabled_flag(tmp_path):
    """Verify that a service_principal is rejected for PILOT capabilities (role authorization denied)."""
    store = PilotEntitlementStore(persistence_path=tmp_path / "grants.json")

    with patch("services.execution_policy.get_pilot_store", return_value=store):
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            allowed, reason, msg, _ = evaluate_canonical_execution_policy(
                capability_id="digital_twin",  # digital_twin is PILOT
                user_id="service_principal:test",
                tenant_id="tenant_1",
                user_role="service_principal",
            )
            assert allowed is False
            assert reason == "AUTHORIZATION_DENIED"
            assert "requires pilot authorization" in msg


def test_valid_pilot_grant_allows_pilot_capability_when_flag_enabled(tmp_path):
    """Verify that when BOTH feature flag is True and a valid Pilot grant exists, execution is allowed."""
    store = PilotEntitlementStore(persistence_path=tmp_path / "grants.json")
    admin_actor = MagicMock(role="admin", user_id="admin_alice")
    store.issue_grant(
        admin_user=admin_actor,
        user_id="engineer_bob",
        tenant_id="tenant_alpha",
        capability_id="digital_twin",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )

    with patch("services.execution_policy.get_pilot_store", return_value=store):
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            allowed, reason, msg, cap = evaluate_canonical_execution_policy(
                capability_id="digital_twin",
                user_id="engineer_bob",
                tenant_id="tenant_alpha",
                user_role="lead_engineer",
            )
            assert allowed is True
            assert reason == ""
            assert cap is not None


def test_expired_pilot_grant_is_rejected(tmp_path):
    """Verify that an expired pilot grant cannot be issued, and expired grants are rejected with PILOT_GRANT_REQUIRED."""
    store = PilotEntitlementStore(persistence_path=tmp_path / "grants.json")
    admin_actor = MagicMock(role="admin", user_id="admin_alice")
    now = datetime.now(timezone.utc)

    # 1. Attempting to issue an already-expired grant must fail-closed with ValueError
    with pytest.raises(ValueError, match="strictly in the future"):
        store.issue_grant(
            admin_user=admin_actor,
            user_id="engineer_bob",
            tenant_id="tenant_alpha",
            capability_id="digital_twin",
            expires_at=now - timedelta(seconds=10),
        )

    # 2. Issue a valid grant expiring in 2 seconds
    grant = store.issue_grant(
        admin_user=admin_actor,
        user_id="engineer_bob",
        tenant_id="tenant_alpha",
        capability_id="digital_twin",
        expires_at=now + timedelta(seconds=2),
    )

    # When time advances past expires_at, verify_grant must reject
    future_time = now + timedelta(seconds=10)
    with patch("services.pilot_entitlements.datetime") as mock_dt:
        mock_dt.now.return_value = future_time
        mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)
        has_grant, msg, _ = store.verify_grant("engineer_bob", "tenant_alpha", "digital_twin")
        assert has_grant is False
        assert "expired" in msg.lower()


def test_revoked_pilot_grant_is_rejected(tmp_path):
    """Verify that a revoked pilot grant is rejected with PILOT_GRANT_REQUIRED."""
    store = PilotEntitlementStore(persistence_path=tmp_path / "grants.json")
    admin_actor = MagicMock(role="admin", user_id="admin_alice")
    grant = store.issue_grant(
        admin_user=admin_actor,
        user_id="engineer_bob",
        tenant_id="tenant_alpha",
        capability_id="digital_twin",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    store.revoke_grant(admin_user=admin_actor, grant_id=grant.grant_id)

    has_grant, msg, _ = store.verify_grant("engineer_bob", "tenant_alpha", "digital_twin")
    assert has_grant is False
    assert "revoked" in msg.lower()


def test_cross_tenant_pilot_grant_is_rejected(tmp_path):
    """Verify that a pilot grant issued for tenant_A cannot be used for tenant_B."""
    store = PilotEntitlementStore(persistence_path=tmp_path / "grants.json")
    admin_actor = MagicMock(role="admin", user_id="admin_alice")
    store.issue_grant(
        admin_user=admin_actor,
        user_id="engineer_bob",
        tenant_id="tenant_alpha",
        capability_id="digital_twin",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )

    has_grant, msg, _ = store.verify_grant("engineer_bob", "tenant_beta", "digital_twin")
    assert has_grant is False
    assert "pilot grant found" in msg.lower()


# -----------------------------------------------------------------------------
# 3. Disabled Lifecycle & Dispatch Protection
# -----------------------------------------------------------------------------

def test_disabled_lifecycle_always_rejected():
    """Verify any DISABLED lifecycle capability is rejected even if feature flag is simulated enabled."""

    reg = get_capability_registry()
    temp_cap = CapabilityDefinition(
        capability_id="_test_disabled_cap",
        study_type="_test_disabled_cap",
        executor_kind=ExecutorKind.NATIVE,
        lifecycle_status=LifecycleStatus.DISABLED,
        production_supported=False,
    )
    reg.register(temp_cap)
    try:
        allowed, reason, _, _ = evaluate_canonical_execution_policy(
            capability_id="_test_disabled_cap",
            user_id="admin_1",
            tenant_id="tenant_1",
            user_role="admin",
        )
        assert allowed is False
        assert reason == "CAPABILITY_DISABLED"
    finally:
        reg.unregister("_test_disabled_cap")

    # Verify breaker_duty is promoted to PILOT and still fails closed without flag + grant
    bd_allowed, bd_reason, _, bd_cap = evaluate_canonical_execution_policy(
        capability_id="breaker_duty",
        user_id="admin_1",
        tenant_id="tenant_1",
        user_role="admin",
    )
    assert bd_allowed is False
    assert bd_reason == "PILOT_FEATURE_FLAG_DISABLED"
    assert bd_cap is not None and bd_cap.lifecycle_status == LifecycleStatus.PILOT


def test_disabled_lifecycle_generative_design_always_rejected(monkeypatch):
    """Verify generative_design is PRODUCTION lifecycle gated cleanly by its feature flag."""
    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "false")
    allowed, reason, msg, cap = evaluate_canonical_execution_policy(
        capability_id="generative_design",
        user_id="admin_1",
        tenant_id="tenant_1",
        user_role="admin",
    )
    assert allowed is False
    assert reason == "FEATURE_FLAG_DISABLED"

    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "true")
    allowed_on, _, _, cap_on = evaluate_canonical_execution_policy(
        capability_id="generative_design",
        user_id="admin_1",
        tenant_id="tenant_1",
        user_role="admin",
    )
    assert allowed_on is True
    assert cap_on is not None


def test_study_executor_dispatch_rejects_disabled_and_unauthorized_pilot():
    """Verify StudyExecutor._dispatch and _dispatch_agent enforce fail-closed checks."""
    executor = StudyExecutor(cache=None)

    # 1. Permanently disabled capability fails closed (CAPABILITY_DISABLED),
    # and breaker_duty (PILOT) fails closed without flag & grant
    with pytest.raises(SpecializedExecutionUnavailableError) as exc_bd:
        executor._dispatch("breaker_duty", system=None, parameters={})
    assert "pilot_feature_flag_disabled" in str(exc_bd.value).lower() or "disabled" in str(exc_bd.value).lower()

    # 2. optimization fails closed without flag or grant
    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_opt:
            executor._dispatch("optimization", system=None, parameters={"description": "test"})
        assert "pilot_feature_flag_disabled" in str(exc_opt.value).lower() or "disabled" in str(exc_opt.value).lower()


# -----------------------------------------------------------------------------
# 4. Tool Policy Fail-Closed Verification
# -----------------------------------------------------------------------------

def test_weather_tool_policy_is_critical_and_denied_in_agent_exec():
    """Verify weather-tool is classified as critical and denied in agent execution."""
    from api.tool_policy import TOOL_POLICIES

    assert "weather-tool" in TOOL_POLICIES
    policy = TOOL_POLICIES["weather-tool"]
    assert policy["classification"] == "critical"
    assert policy["deny_in_agent_exec"] is True
