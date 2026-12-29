"""tests/test_distributed_counters_p1k.py — P1-K contracts.

Launch remediation P1-K (verified defect: chat rate limiter was per-process
in-memory — multi-replica deployments each granted a full window, so the
effective limit was N× configured; no per-tenant LLM spend gate existed).

Contracts (in-memory adapter — deterministic; Redis selection is a separate
contract test with a stubbed client factory):
* Chat limiter raises 429 at exactly RATE_LIMIT_REQUESTS+1 (distributed counter).
* LLM spend counter: unlimited when cap unset; blocks (429 LLM_SPEND_CAP_REACHED)
  when cap reached; counts actual usage; per-tenant isolation.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

import api.chat_stream as cs
from api.distributed_counters import (
    get_counter,
    incr_with_ttl,
    reset_distributed_counters_for_tests,
)


@pytest.fixture(autouse=True)
def _clean_counters(monkeypatch):
    monkeypatch.delenv("LLM_SPEND_CAP_PER_TENANT_PER_DAY", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("USE_REDIS_COUNTERS", raising=False)
    monkeypatch.setattr("api.distributed_counters._REDIS_TRIED", True)
    monkeypatch.setattr("api.distributed_counters._REDIS_CLIENT", None)
    reset_distributed_counters_for_tests()
    yield
    reset_distributed_counters_for_tests()


def test_chat_limiter_raises_at_configured_threshold(monkeypatch):
    monkeypatch.setattr(cs, "RATE_LIMIT_REQUESTS", 3)
    monkeypatch.setattr(cs, "RATE_LIMIT_WINDOW_SECONDS", 60)
    for _ in range(3):
        cs.enforce_chat_rate_limit("user-p1k-1")  # allowed
    with pytest.raises(HTTPException) as exc:
        cs.enforce_chat_rate_limit("user-p1k-1")
    assert exc.value.status_code == 429
    assert exc.value.detail["code"] == "RATE_LIMITED"


def test_chat_limiter_is_per_user_isolated(monkeypatch):
    monkeypatch.setattr(cs, "RATE_LIMIT_REQUESTS", 1)
    monkeypatch.setattr(cs, "RATE_LIMIT_WINDOW_SECONDS", 60)
    cs.enforce_chat_rate_limit("user-a")
    with pytest.raises(HTTPException):
        cs.enforce_chat_rate_limit("user-a")
    cs.enforce_chat_rate_limit("user-b")  # different user unaffected


def test_llm_spend_unlimited_when_cap_unset():
    cs.record_llm_spend("tenant_x", 1000)
    cs.record_llm_spend("tenant_x", 2000)
    cs.check_llm_spend_allowance("tenant_x")  # no cap → never raises


def test_llm_spend_blocks_at_cap_and_counts_usage():
    import os

    os.environ["LLM_SPEND_CAP_PER_TENANT_PER_DAY"] = "5000"
    cs.record_llm_spend("tenant_y", 3000)
    cs.check_llm_spend_allowance("tenant_y")  # under cap
    cs.record_llm_spend("tenant_y", 2500)
    with pytest.raises(HTTPException) as exc:
        cs.check_llm_spend_allowance("tenant_y")
    assert exc.value.status_code == 429
    assert exc.value.detail["code"] == "LLM_SPEND_CAP_REACHED"
    # Counter counted actual usage exactly: 3000 + 2500 = 5500
    assert get_counter("llmspend:tenant_y", 86400) == 5500


def test_llm_spend_is_per_tenant_isolated():
    import os

    os.environ["LLM_SPEND_CAP_PER_TENANT_PER_DAY"] = "1000"
    cs.record_llm_spend("tenant_a", 900)
    cs.check_llm_spend_allowance("tenant_b")  # tenant_b spent nothing
    cs.record_llm_spend("tenant_b", 500)
    cs.check_llm_spend_allowance("tenant_b")


def test_redis_adapter_selected_when_configured(monkeypatch):
    """Contract: Redis client factory engages when REDIS_URL is set (stubbed module)."""
    import sys
    import types

    import api.distributed_counters as dc

    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(dc, "_REDIS_TRIED", False)
    monkeypatch.setattr(dc, "_REDIS_CLIENT", None)

    store: dict = {}

    class _StubRedis:
        def __init__(self, *a, **k):
            pass

        @staticmethod
        def from_url(*a, **k):
            return _instance

        def ping(self):
            return True

        def incrby(self, key, amount):
            store[key] = store.get(key, 0) + amount
            return store[key]

        def expire(self, key, ttl):
            return True

        def get(self, key):
            return store.get(key, 0)

    _instance = _StubRedis()
    monkeypatch.setitem(sys.modules, "redis", types.SimpleNamespace(Redis=_StubRedis))

    client = dc._get_redis_client()
    assert client is not None
    value = dc.incr_with_ttl("k", 60)
    assert value == 1
    assert store["k"] == 1


def test_large_amounts_do_not_allocate_per_unit(monkeypatch):
    """Regression: a spend record of N tokens used to append N timestamps."""
    import api.distributed_counters as dc
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("USE_REDIS_COUNTERS", raising=False)
    monkeypatch.setattr(dc, "_REDIS_TRIED", True)
    monkeypatch.setattr(dc, "_REDIS_CLIENT", None)
    dc.reset_distributed_counters_for_tests()
    try:
        assert dc.incr_with_ttl("llmspend:big", 86400, amount=1_000_000_000) == 1_000_000_000
        assert dc.incr_with_ttl("llmspend:big", 86400, amount=7) == 1_000_000_007
        assert dc.get_counter("llmspend:big", 86400) == 1_000_000_007
        assert len(dc._MEMORY_COUNTERS["llmspend:big"]) == 2
    finally:
        dc.reset_distributed_counters_for_tests()
