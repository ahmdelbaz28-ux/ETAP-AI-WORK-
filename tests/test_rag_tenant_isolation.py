"""
tests/test_rag_tenant_isolation.py — RAG Store Multi-Tenant Isolation Tests (P0).

Proves that RAGRetriever and DistributedRAGRetriever strictly partition all
stored vectors and queries by tenant_id, preventing cross-tenant data leakage.
"""

import json
from unittest.mock import AsyncMock, patch

import pytest

from api.rag_retriever import RAGRetriever, get_rag_retriever, reset_rag_retriever
from api.rag_retriever_redis import DistributedRAGRetriever, reset_distributed_rag_retriever


@pytest.fixture(autouse=True)
def clean_rag_stores():
    reset_rag_retriever()
    reset_distributed_rag_retriever()
    yield
    reset_rag_retriever()
    reset_distributed_rag_retriever()


@pytest.mark.asyncio
async def test_in_memory_rag_tenant_isolation():
    """Verify Tenant B cannot retrieve Tenant A's indexed study results."""
    rag = RAGRetriever(similarity_threshold=0.70)

    # Tenant A indexes proprietary network study
    await rag.index_result(
        result_id="study_tenant_a_001",
        summary={"study_type": "load_flow", "critical_substation": "AlphaSub", "voltage_kv": 220.0},
        metadata={"agent_handle": "load_flow_agent", "project": "Confidential Grid A"},
        tenant_id="tenant_a",
    )

    # Tenant B queries for the exact same terms
    results_b = await rag.retrieve(
        query="Confidential Grid A AlphaSub load flow 220kV",
        system_context={"critical_substation": "AlphaSub"},
        agent_handle="load_flow_agent",
        tenant_id="tenant_b",
    )
    assert len(results_b) == 0, "Tenant B must not retrieve Tenant A's study result"

    # Tenant A queries and retrieves its own result
    results_a = await rag.retrieve(
        query="Confidential Grid A AlphaSub load flow 220kV",
        system_context={"critical_substation": "AlphaSub"},
        agent_handle="load_flow_agent",
        tenant_id="tenant_a",
    )
    assert len(results_a) == 1
    assert results_a[0].result_id == "study_tenant_a_001"
    assert results_a[0].summary["critical_substation"] == "AlphaSub"


@pytest.mark.asyncio
async def test_rag_empty_or_whitespace_tenant_fails_closed():
    """Empty or whitespace tenant_id must fail closed with ValueError."""
    rag = RAGRetriever()

    with pytest.raises(ValueError, match="tenant_id is required"):
        await rag.index_result(
            result_id="res_1",
            summary={"study_type": "load_flow"},
            tenant_id="",
        )

    with pytest.raises(ValueError, match="tenant_id is required"):
        await rag.retrieve(
            query="test query",
            tenant_id="   ",
        )


@pytest.mark.asyncio
async def test_distributed_rag_redis_keyspace_partitioning():
    """Verify Redis keys are partitioned by tenant_id."""
    mock_redis = AsyncMock()
    # Mock hscan returning empty for tenant_b and match for tenant_a
    mock_redis.hscan.side_effect = lambda key, cursor=0, count=100: (
        (0, {"res_a_1": json.dumps({
            "summary": {"study_type": "short_circuit", "ikss_ka": 40.0},
            "metadata": {"agent_handle": "short_circuit_agent"},
            "agent_handle": "short_circuit_agent",
            "tokens_set": ["short", "circuit", "fault"],
            "embedding": [0.1] * 512,
            "indexed_at": 1000.0,
            "tenant_id": "tenant_a",
        })}) if "tenant_a" in key else (0, {})
    )

    with patch("api.rag_retriever_redis.get_redis", return_value=mock_redis):
        rag = DistributedRAGRetriever(similarity_threshold=0.1)

        # Index for tenant_a
        await rag.index_result(
            result_id="res_a_1",
            summary={"study_type": "short_circuit"},
            tenant_id="tenant_a",
        )
        # Check that hset was called on key containing tenant_a
        called_key = mock_redis.hset.call_args[0][0]
        assert called_key == "rag:tenant_a:index", f"Expected rag:tenant_a:index, got {called_key}"

        # Retrieve as tenant_b
        results_b = await rag.retrieve(
            query="short circuit fault",
            agent_handle="short_circuit_agent",
            tenant_id="tenant_b",
        )
        assert len(results_b) == 0

        # Retrieve as tenant_a
        results_a = await rag.retrieve(
            query="short circuit fault",
            agent_handle="short_circuit_agent",
            tenant_id="tenant_a",
        )
        assert len(results_a) == 1
        assert results_a[0].result_id == "res_a_1"


@pytest.mark.asyncio
async def test_rag_omitted_or_default_tenant_fails_closed():
    """Omitted, None, empty, whitespace, and 'default' tenant_id must fail closed."""
    for rag in (RAGRetriever(), DistributedRAGRetriever()):
        # 1. Omitted tenant_id
        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.index_result(result_id="r1", summary={"test": 1})

        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.retrieve(query="test query")

        # 2. None tenant_id
        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.index_result(result_id="r1", summary={"test": 1}, tenant_id=None)

        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.retrieve(query="test query", tenant_id=None)

        # 3. 'default' tenant_id
        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.index_result(result_id="r1", summary={"test": 1}, tenant_id="default")

        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.retrieve(query="test query", tenant_id="default")

        # 4. Whitespace tenant_id
        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.index_result(result_id="r1", summary={"test": 1}, tenant_id="   ")

        with pytest.raises(ValueError, match="Valid, non-default tenant_id is required"):
            await rag.retrieve(query="test query", tenant_id=" \t ")


@pytest.mark.asyncio
async def test_distributed_rag_fallback_to_memory_preserves_tenant():
    """When Redis fails, fallback must use caller's validated tenant, never default."""
    from unittest.mock import patch

    get_rag_retriever().threshold = 0.50
    rag = DistributedRAGRetriever(similarity_threshold=0.50)
    # Mock Redis to fail
    with patch("api.rag_retriever_redis.get_redis", side_effect=ConnectionError("Redis down")):
        # Index in fallback
        await rag.index_result(
            result_id="res_fallback_1",
            summary={"study_type": "load_flow", "critical_substation": "AlphaSub", "voltage_kv": 220.0},
            metadata={"agent_handle": "load_flow_agent", "project": "Confidential Grid A"},
            tenant_id="tenant_alpha",
        )

        # Query from tenant_beta should find nothing
        res_beta = await rag.retrieve(
            query="Confidential Grid A AlphaSub load flow 220kV",
            system_context={"critical_substation": "AlphaSub"},
            agent_handle="load_flow_agent",
            tenant_id="tenant_beta",
        )
        assert len(res_beta) == 0

        # Query from tenant_alpha should retrieve
        res_alpha = await rag.retrieve(
            query="Confidential Grid A AlphaSub load flow 220kV",
            system_context={"critical_substation": "AlphaSub"},
            agent_handle="load_flow_agent",
            tenant_id="tenant_alpha",
        )
        assert len(res_alpha) == 1
        assert res_alpha[0].result_id == "res_fallback_1"


@pytest.mark.asyncio
async def test_agent_executor_tenant_isolation_fails_closed():
    """Tool execution without a valid non-default tenant_id must raise HTTP 403."""
    from fastapi import HTTPException

    from api.agent_executor import ToolPlan, submit_plan
    from api.dependencies import CurrentUser

    # User with empty tenant_id
    user_no_tenant = CurrentUser(
        user_id="u1", username="u1", email="u1@test.com", role="engineer", tenant_id="", is_active=True
    )
    plan = ToolPlan(tool="load_flow_agent", args={"goal": "test"})
    with pytest.raises(HTTPException) as exc_info:
        await submit_plan(plan, user=user_no_tenant)
    assert exc_info.value.status_code == 403
    assert "INVALID_TENANT_IDENTITY" in str(exc_info.value.detail)

    # User with 'default' tenant_id
    user_default_tenant = CurrentUser(
        user_id="u2", username="u2", email="u2@test.com", role="engineer", tenant_id="default", is_active=True
    )
    with pytest.raises(HTTPException) as exc_info:
        await submit_plan(plan, user=user_default_tenant)
    assert exc_info.value.status_code == 403
    assert "INVALID_TENANT_IDENTITY" in str(exc_info.value.detail)


