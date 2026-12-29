"""tests/test_remediation_coverage_gaps.py — targeted tests for the specific
uncovered branches identified by the SonarCloud quality gate (P1-I/J/K + 2.2).

Every test covers a branch the gate measured as missed:
* distributed_counters Redis paths: URL composition, ping-failure fallback,
  incr failure → memory fallback, get_counter via Redis, reset cleanup (scan+delete).
* etap_expert_agent guide layer: adms/wrong/incomplete classifications prepend
  the cited guide block; no_hits; unavailable (exception) path.
"""

from __future__ import annotations

import sys
import types

import pytest

import api.distributed_counters as dc


class _FakeRedis:
    """Deterministic Redis double: configurable ping failure, records calls."""

    def __init__(self, fail_ping: bool = False, fail_ops: bool = False):
        self.store: dict = {}
        self.fail_ping = fail_ping
        self.fail_ops = fail_ops
        self.deleted: list = []
        self.scanned = 0

    @staticmethod
    def from_url(*a, **k):
        return _instance

    def ping(self):
        if _instance.fail_ping:
            raise ConnectionError("ping refused")
        return True

    def incrby(self, key, amount):
        if _instance.fail_ops:
            raise ConnectionError("incr refused")
        self.store[key] = self.store.get(key, 0) + amount
        return self.store[key]

    def expire(self, key, ttl):
        return True

    def get(self, key):
        return self.store.get(key, 0)

    def scan_iter(self, match=None, count=None):
        self.scanned += 1
        import fnmatch

        return [k for k in list(self.store) if fnmatch.fnmatch(k, match or "*")]

    def delete(self, *keys):
        self.deleted.extend(keys)
        for k in keys:
            self.store.pop(k, None)


_instance = _FakeRedis()


@pytest.fixture
def redis_env(monkeypatch):
    """Activate the Redis adapter with the stub module injected."""
    global _instance
    _instance = _FakeRedis()
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(dc, "_REDIS_TRIED", False)
    monkeypatch.setattr(dc, "_REDIS_CLIENT", None)
    monkeypatch.setitem(sys.modules, "redis", types.SimpleNamespace(Redis=_FakeRedis))
    yield _instance
    monkeypatch.setattr(dc, "_REDIS_TRIED", False)
    monkeypatch.setattr(dc, "_REDIS_CLIENT", None)


# ── distributed_counters: Redis adapter paths ────────────────────────────────


def test_redis_ping_failure_degrades_to_memory(redis_env, monkeypatch):
    """_get_redis_client: ping failure → warning + None → memory adapter serves."""
    _instance.fail_ping = True
    assert dc._get_redis_client() is None
    # incr falls through to memory and still works
    assert dc.incr_with_ttl("chatrl:x", 60) == 1


def test_redis_url_composed_from_host_port_password(monkeypatch):
    """USE_REDIS_COUNTERS=true composes the URL from REDIS_HOST/PORT/PASSWORD."""
    captured = {}

    class _Capture(_FakeRedis):
        @staticmethod
        def from_url(url, *a, **k):
            captured["url"] = url
            return _instance

    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("USE_REDIS_COUNTERS", "true")
    monkeypatch.setenv("REDIS_HOST", "redis-host")
    monkeypatch.setenv("REDIS_PORT", "6380")
    monkeypatch.setenv("REDIS_PASSWORD", "secret-pw")
    monkeypatch.setattr(dc, "_REDIS_TRIED", False)
    monkeypatch.setattr(dc, "_REDIS_CLIENT", None)
    monkeypatch.setitem(sys.modules, "redis", types.SimpleNamespace(Redis=_Capture))
    dc._get_redis_client()
    assert captured["url"] == "redis://:secret-pw@redis-host:6380/0"


def test_redis_incr_failure_falls_back_to_memory(redis_env):
    """incr_with_ttl: a Redis operation failure degrades to the memory adapter."""
    _instance.fail_ops = True
    assert dc.incr_with_ttl("chatrl:fail", 60) == 1
    assert dc.incr_with_ttl("chatrl:fail", 60) == 2


def test_get_counter_reads_through_redis(redis_env):
    dc.incr_with_ttl("llmspend:t1", 86400, amount=125)
    assert dc.get_counter("llmspend:t1", 86400) == 125


def test_reset_clears_active_redis_keys(redis_env):
    dc.incr_with_ttl("chatrl:u1", 60)
    dc.incr_with_ttl("llmspend:t9", 86400, amount=5)
    dc.reset_distributed_counters_for_tests()
    assert _instance.deleted, "reset must delete counter keys from Redis"
    assert any("chatrl:" in k for k in _instance.deleted)
    assert any("llmspend:" in k for k in _instance.deleted)
    assert dc.get_counter("chatrl:u1", 60) == 0


# ── etap_expert_agent: guide layer across classifications ────────────────────


class _GuideRAG:
    chunks = ["c1"]

    def __init__(self):
        self.behavior = "hits"

    def search(self, query, top_k=5):
        if self.behavior == "raise":
            raise RuntimeError("search exploded")
        if self.behavior == "no_hits":
            return []
        return [
            {"chapter": "Ch. 3 Load Flow", "page": 88, "content": "Open the Study Case toolbar."}
        ]


@pytest.fixture
def guide(monkeypatch):
    import agents.etap_expert_agent as exa

    rag = _GuideRAG()
    monkeypatch.setattr(exa, "_GUIDE_RAG_SINGLETON", rag)
    monkeypatch.setattr(exa, "_GUIDE_RAG_TRIED", True)
    return rag


def _answer(agent, q):
    return agent.answer(q)


def test_guide_cited_block_prepends_adms_classification(guide, monkeypatch):
    from agents.etap_expert_agent import ETAPExpertAgent

    agent = ETAPExpertAgent()
    result = _answer(agent, "run ADMS switching order for feeder 12")
    assert result["classification"] == "adms"
    assert "Ch. 3 Load Flow" in result["response"]
    assert result["guide_retrieval"]["status"] == "hits"


def test_guide_cited_block_prepends_wrong_classification(guide):
    from agents.etap_expert_agent import ETAPExpertAgent

    agent = ETAPExpertAgent()
    result = _answer(agent, "use ETAP to calculate motor hp from load flow results wrongly described")
    assert result["classification"] in ("wrong", "complete", "incomplete")
    assert "Ch. 3 Load Flow" in result["response"]


def test_guide_no_hits_keeps_answer_without_fallback_note(guide):
    from agents.etap_expert_agent import ETAPExpertAgent

    guide.behavior = "no_hits"
    agent = ETAPExpertAgent()
    result = _answer(agent, "short circuit procedure")
    assert result["guide_retrieval"]["status"] == "no_hits"
    assert "ETAP Guide corpus not deployed" not in result["response"]


def test_guide_search_exception_reports_unavailable(guide):
    from agents.etap_expert_agent import ETAPExpertAgent

    guide.behavior = "raise"
    agent = ETAPExpertAgent()
    result = _answer(agent, "short circuit procedure")
    assert result["guide_retrieval"]["status"] == "unavailable"
    assert "search exploded" in result["guide_retrieval"]["error"]
