"""
Regression tests for P0-A (Canonical Production Feature-Flag Bypass) and P0-B (Study Types Catalog).

Verifies:
1. All 8 production capabilities requiring flag enforcement:
   - harmonic_analysis
   - optimal_power_flow
   - motor_starting
   - transient_stability
   - cable_sizing
   - earth_grid
   - renewable_integration
   - battery_storage
   reject execution when their feature flag is disabled, missing, or uninitialized.
2. Defense-in-depth in AgentEngineeringExecutor rejects disabled capabilities before invoking the agent.
3. Asserts that the underlying agent/solver is never invoked when rejected.
4. Gated capabilities (GATED_CAPABILITY_KEYS) cannot be bypassed.
5. In non-dev environments (staging/production), missing authoritative snapshot or env override fails closed.
6. Diagnostic API reports actual effective_enabled state.
7. Study types catalog (/api/v1/studies/types) safely reports enabled and disabled studies with zero crash.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest

import api.feature_flags as ff
from api.shared_handlers import build_study_types_catalog
from core.exceptions import SpecializedExecutionUnavailableError
from engine.capability_registry import (
    ExecutorKind,
    get_capability_registry,
    reset_capability_registry,
)
from services.execution_orchestrator import (
    AgentEngineeringExecutor,
    ExecutionOrchestrator,
    InMemoryExecutionStateStore,
)
from services.execution_request import ExecutionRequest

PRODUCTION_FLAGGED_CAPABILITIES = [
    "harmonic_analysis",
    "optimal_power_flow",
    "motor_starting",
    "transient_stability",
    "cable_sizing",
    "earth_grid",
    "renewable_integration",
    "battery_storage",
]


@pytest.fixture(autouse=True)
def _clean_registry_and_flags():
    """Reset capability registry before each test."""
    reset_capability_registry()
    yield
    reset_capability_registry()


@pytest.mark.asyncio
@pytest.mark.parametrize("cap_key", PRODUCTION_FLAGGED_CAPABILITIES)
async def test_production_capability_fails_closed_when_flag_disabled(cap_key: str):
    """Prove that each of the 8 production capabilities fails closed when its feature flag is False."""
    reg = get_capability_registry()
    cap = reg.get(cap_key)
    assert cap is not None, f"Capability {cap_key} must be registered"
    assert cap.feature_flag, f"Capability {cap_key} must declare a feature_flag"

    mock_agent = AsyncMock()
    mock_executor = AgentEngineeringExecutor(agent_registry={cap_key: mock_agent})
    orchestrator = ExecutionOrchestrator(
        state_store=InMemoryExecutionStateStore(),
    )
    orchestrator.register_executor(ExecutorKind.AGENT, mock_executor)

    req = ExecutionRequest(
        capability_id=cap_key,
        capability_version=cap.version,
        parameters={"study_type": cap_key, "bus_data": {}, "branch_data": {}},
        tenant_id="test_tenant",
        user_id="test_user",
        request_id=f"req_{cap_key}",
    )

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        # 1. Test ExecutionOrchestrator central gate
        res = await orchestrator.execute(req)
        assert res.success is False
        assert res.status == "rejected"
        assert res.provenance.get("rejection_reason") in ("FEATURE_FLAG_DISABLED", "PILOT_FEATURE_FLAG_DISABLED")
        assert mock_agent.execute.call_count == 0

        # 2. Test AgentEngineeringExecutor defense-in-depth gate
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            await mock_executor.execute(req)
        assert "FEATURE_FLAG_DISABLED" in str(exc_info.value) or "disabled" in str(exc_info.value).lower()
        assert mock_agent.execute.call_count == 0


@pytest.mark.asyncio
async def test_agent_is_never_invoked_when_flag_is_disabled():
    """Verify that neither the agent nor any solver is called when capability flag is disabled."""
    reg = get_capability_registry()
    cap = reg.get("harmonic_analysis")
    assert cap is not None

    mock_agent = AsyncMock()
    executor = AgentEngineeringExecutor(agent_registry={"harmonic_analysis": mock_agent})

    req = ExecutionRequest(
        capability_id="harmonic_analysis",
        capability_version=cap.version,
        parameters={},
        tenant_id="test_tenant",
        user_id="test_user",
        request_id="req_test_agent_not_invoked",
    )

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        with pytest.raises(SpecializedExecutionUnavailableError):
            await executor.execute(req)

    assert mock_agent.execute.call_count == 0


def test_missing_or_uninitialized_flag_snapshot_fails_closed():
    """In non-dev environments, uninitialized snapshot or missing key strictly returns False."""
    with patch.object(ff, "_is_dev_test_env", return_value=False):
        # 1. Authoritative snapshot uninitialized
        with patch.object(ff, "_FLAGS_INITIALIZED_FROM_DB", False):
            with patch.dict(os.environ, {"FEATURE_FLAG_HARMONIC_ANALYSIS": "true"}):
                assert ff.is_strict_feature_enabled("harmonic_analysis") is False
                assert ff.is_strict_feature_enabled("optimal_power_flow") is False
                assert ff.is_strict_feature_enabled("non_existent_flag") is False

        # 2. Authoritative snapshot initialized but key missing
        with patch.object(ff, "_FLAGS_INITIALIZED_FROM_DB", True):
            with patch.object(ff, "_RUNTIME_FLAGS_SNAPSHOT", {}):
                with patch.dict(os.environ, {"FEATURE_FLAG_HARMONIC_ANALYSIS": "true"}):
                    assert ff.is_strict_feature_enabled("harmonic_analysis") is False


def test_gated_capability_keys_cannot_be_overridden():
    """Gated capabilities like scada or digital_twin remain False and cannot be overridden."""
    for gated_key in ff.GATED_CAPABILITY_KEYS:
        with patch.dict(os.environ, {f"FEATURE_FLAG_{gated_key.upper()}": "true"}):
            with patch.object(ff, "_FLAGS_INITIALIZED_FROM_DB", True):
                with patch.object(ff, "_RUNTIME_FLAGS_SNAPSHOT", {gated_key: {"enabled": True}}):
                    assert ff.is_strict_feature_enabled(gated_key) is False


def test_diagnostic_api_reports_effective_enabled():
    """Diagnostic flag item formatter reports effective_enabled using is_strict_feature_enabled."""
    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        formatted = ff._format_flag_item("harmonic_analysis", {"enabled": True, "description": "Test"}, env="staging")
        assert formatted["effective_enabled"] is False

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        formatted = ff._format_flag_item("harmonic_analysis", {"enabled": True, "description": "Test"}, env="staging")
        assert formatted["effective_enabled"] is True


def test_study_types_catalog_structure_and_safe_filtering():
    """Test that build_study_types_catalog returns enabled studies and formatted disabled studies with no crash."""
    catalog = build_study_types_catalog()
    assert "study_types" in catalog
    assert "disabled_studies" in catalog
    assert isinstance(catalog["study_types"], list)
    assert isinstance(catalog["disabled_studies"], list)

    for entry in catalog["disabled_studies"]:
        assert "study_type" in entry
        assert "status" in entry
        assert "reason" in entry
        assert "description" in entry
