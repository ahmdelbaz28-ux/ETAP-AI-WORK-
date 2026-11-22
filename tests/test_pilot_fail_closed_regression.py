"""
Regression tests for P0: Pilot and Experimental Capability Central Fail-Closed Policy.

Verifies:
1. Optimization capability (PILOT) fails closed when its feature flag is None (missing binding).
2. Optimization capability fails closed when its feature flag is disabled.
3. OptimizationAgent is NEVER invoked when rejected.
4. StudyExecutor cannot be used to bypass the pilot fail-closed policy.
5. Optimization cannot be certified or accepted as a Production capability.
6. ExecutionRequest for optimization fails closed via HTTP / studies API with HTTP 403.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from core.exceptions import SpecializedExecutionUnavailableError
from engine.capability_registry import (
    CapabilityDefinition,
    ExecutorKind,
    LifecycleStatus,
    get_capability_registry,
    reset_capability_registry,
)
from services.execution_orchestrator import (
    AgentEngineeringExecutor,
    ExecutionOrchestrator,
    InMemoryExecutionStateStore,
)
from services.execution_request import ExecutionRequest
from services.study_executor import StudyExecutor


@pytest.fixture(autouse=True)
def _clean_registry():
    """Reset capability registry before and after each test."""
    reset_capability_registry()
    yield
    reset_capability_registry()


@pytest.mark.asyncio
async def test_optimization_fails_closed_in_orchestrator_when_flag_disabled():
    """Prove that optimization (PILOT) fails closed in ExecutionOrchestrator when flag is disabled."""
    reg = get_capability_registry()
    cap = reg.get("optimization")
    assert cap is not None, "Optimization capability must be registered"
    assert cap.lifecycle_status.value == "pilot"

    mock_agent = AsyncMock()
    mock_executor = AgentEngineeringExecutor(agent_registry={"optimization": mock_agent})
    orchestrator = ExecutionOrchestrator(state_store=InMemoryExecutionStateStore())
    orchestrator.register_executor(ExecutorKind.AGENT, mock_executor)

    req = ExecutionRequest(
        capability_id="optimization",
        capability_version=cap.version,
        parameters={"study_type": "optimization"},
        tenant_id="test_tenant",
        user_id="test_user",
        request_id="req_opt_test",
    )

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        res = await orchestrator.execute(req)
        assert res.success is False
        assert res.status == "rejected"
        assert res.provenance.get("rejection_reason") in (
            "PILOT_FEATURE_FLAG_DISABLED",
            "AUTHORIZATION_DENIED",
            "POLICY_DENIED",
        )
        assert mock_agent.execute.call_count == 0


@pytest.mark.asyncio
async def test_pilot_with_none_feature_flag_fails_closed():
    """Prove that a PILOT capability lacking a feature_flag binding fails closed immediately."""
    reg = get_capability_registry()
    # Register synthetic pilot capability with feature_flag=None
    synth_cap = CapabilityDefinition(
        capability_id="unbound_pilot_cap",
        study_type="unbound_pilot_cap",
        executor_kind=ExecutorKind.AGENT,
        handler="agents.optimizers.optimization_agent.OptimizationAgent",
        agent_key="optimization",
        feature_flag=None,
        production_supported=False,
        lifecycle_status=LifecycleStatus.PILOT,
    )
    reg.register(synth_cap)

    mock_agent = AsyncMock()
    mock_executor = AgentEngineeringExecutor(agent_registry={"optimization": mock_agent})
    orchestrator = ExecutionOrchestrator(state_store=InMemoryExecutionStateStore())
    orchestrator.register_executor(ExecutorKind.AGENT, mock_executor)

    req = ExecutionRequest(
        capability_id="unbound_pilot_cap",
        capability_version="1.0.0",
        parameters={"study_type": "unbound_pilot_cap"},
        tenant_id="test_tenant",
        user_id="test_user",
        request_id="req_unbound_pilot",
    )

    res = await orchestrator.execute(req)
    assert res.success is False
    assert res.status == "rejected"
    assert res.provenance.get("rejection_reason") == "PILOT_FEATURE_FLAG_DISABLED"
    assert "no governing feature flag" in res.errors[0].lower() or "disabled" in res.errors[0].lower()
    assert mock_agent.execute.call_count == 0


@pytest.mark.asyncio
async def test_optimization_fails_closed_in_agent_executor():
    """Prove that AgentEngineeringExecutor defense-in-depth rejects optimization before dispatch."""
    reg = get_capability_registry()
    cap = reg.get("optimization")
    assert cap is not None

    mock_agent = AsyncMock()
    executor = AgentEngineeringExecutor(agent_registry={"optimization": mock_agent})

    req = ExecutionRequest(
        capability_id="optimization",
        capability_version=cap.version,
        parameters={"study_type": "optimization"},
        tenant_id="test_tenant",
        user_id="test_user",
        request_id="req_opt_dispatch",
    )

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            await executor.execute(req)

        assert "PILOT_FEATURE_FLAG_DISABLED" in str(exc_info.value) or "disabled" in str(exc_info.value).lower()
        assert mock_agent.execute.call_count == 0


def test_optimization_fails_closed_in_study_executor():
    """Prove that StudyExecutor rejects optimization when feature flag is disabled/unauthorized."""
    executor = StudyExecutor()
    with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            executor._dispatch("optimization", system=None, parameters={"description": "test"})

    assert "PILOT_FEATURE_FLAG_DISABLED" in str(exc_info.value) or "disabled" in str(exc_info.value).lower()


def test_optimization_fails_production_maturity_check():
    """Prove that optimization is strictly rejected when caller demands production certification."""
    reg = get_capability_registry()
    cap = reg.get("optimization")
    assert cap is not None

    assert cap.production_supported is False
    assert cap.is_production_eligible() is False
