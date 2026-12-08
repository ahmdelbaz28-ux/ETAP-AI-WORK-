"""Tests for A-06: Deterministic study-only cache in chat stream."""

from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import api.chat_stream as chat_stream
from api.semantic_cache import reset_semantic_cache
from api.semantic_cache_redis import (
    get_distributed_semantic_cache,
    reset_distributed_semantic_cache,
)


def _parse_sse(events: list[str]) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for raw in events:
        cur = ""
        for line in raw.splitlines():
            if line.startswith("event:"):
                cur = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                out.append((cur or "message", json.loads(line.split(":", 1)[1].strip())))
    return out


@pytest.fixture(autouse=True)
async def _reset_caches(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("REDIS_SOCKET_CONNECT_TIMEOUT", "0.2")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", "0.2")
    monkeypatch.delenv("CHAT_STUDY_CACHE_TTL_SECONDS", raising=False)
    await get_distributed_semantic_cache().clear()
    reset_semantic_cache()
    reset_distributed_semantic_cache()
    yield
    await get_distributed_semantic_cache().clear()
    reset_semantic_cache()
    reset_distributed_semantic_cache()


def _sample_system() -> dict:
    return {
        "base_mva": 100.0,
        "buses": [
            {"id": 1, "name": "Slack", "type": "slack", "voltage_kv": 13.8},
            {"id": 2, "name": "LoadBus", "type": "pq", "voltage_kv": 13.8, "load_mw": 5.0},
        ],
        "lines": [{"from": 1, "to": 2, "r": 0.01, "x": 0.05}],
    }


def _ctx(tenant_id: str = "tenant-a06", session_id: str = "sess-a06"):
    return SimpleNamespace(
        session_id=session_id,
        tenant_id=tenant_id,
        user_id="user-a06",
        project_id="proj-a06",
        active_revision="Rev-0",
    )


@pytest.mark.asyncio
async def test_identical_study_run_hits_cache_and_emits_cache_hit_event():
    calls = 0

    async def fake_dispatch(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "orchestrated": True,
            "result": {"converged": True, "max_v_pu": 1.0},
            "formatted_response": "Load flow converged cleanly.",
        }

    with patch("engine.unified_chat_core.dispatch_chat_to_orchestrator", side_effect=fake_dispatch):
        with patch("engine.unified_chat_core.AgentRunStore.save_run", AsyncMock()):
            ev1 = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(session_id="sess-1"),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]
            ev2 = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow again",
                    context=_ctx(session_id="sess-2"),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]

    assert calls == 1  # second call served deterministically from cache
    p1 = _parse_sse(ev1)
    p2 = _parse_sse(ev2)
    assert not any(e == "cache_hit" for e, _ in p1)
    cache_ev = next(d for e, d in p2 if e == "cache_hit")
    assert cache_ev["study_type"] == "load_flow"
    assert isinstance(cache_ev["elapsed_savings_ms"], int)
    done2 = next(d for e, d in p2 if e == "done")
    assert done2["cache_hit"] is True
    assert done2["cache_key"] == cache_ev["cache_key"]


@pytest.mark.asyncio
async def test_cache_key_isolates_tenants_and_version_metadata(monkeypatch: pytest.MonkeyPatch):
    calls = 0

    async def fake_dispatch(**kwargs):
        nonlocal calls
        calls += 1
        return {"orchestrated": True, "result": {"ok": True}, "formatted_response": "ok"}

    with patch("engine.unified_chat_core.dispatch_chat_to_orchestrator", side_effect=fake_dispatch):
        with patch("engine.unified_chat_core.AgentRunStore.save_run", AsyncMock()):
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(tenant_id="tenant-A"),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]
            # Different tenant -> MUST miss
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(tenant_id="tenant-B"),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]
            # Different engine version -> MUST miss
            monkeypatch.setattr(chat_stream, "_get_engine_version", lambda: "9.9.9")
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(tenant_id="tenant-A"),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]
            # Different prompts.json version -> MUST miss
            monkeypatch.setattr(chat_stream, "_get_prompts_manifest_version", lambda: "9.0.0")
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(tenant_id="tenant-A"),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]

    assert calls == 4


@pytest.mark.asyncio
async def test_exact_match_only_rejects_similar_vectors_even_when_openai_key_present(
    monkeypatch: pytest.MonkeyPatch,
):
    """Numerical engineering studies must never serve an approximate cosine similarity hit."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a06-embed-enable-12345")
    calls = 0

    async def fake_dispatch(**kwargs):
        nonlocal calls
        calls += 1
        return {"orchestrated": True, "result": {"call": calls}, "formatted_response": f"run {calls}"}

    sys_a = _sample_system()
    sys_b = _sample_system()
    sys_b["buses"][1]["load_mw"] = 5.1  # small delta: must NOT reuse sys_a's study result!
    exact_ctx = _ctx(tenant_id=f"tenant-a06-exact-{uuid.uuid4().hex[:8]}")

    with patch("engine.unified_chat_core.dispatch_chat_to_orchestrator", side_effect=fake_dispatch):
        with patch("engine.unified_chat_core.AgentRunStore.save_run", AsyncMock()):
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=exact_ctx,
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=sys_a,
                )
            ]
            ev_b = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=exact_ctx,
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=sys_b,
                )
            ]

    assert calls == 2
    assert not any(e == "cache_hit" for e, _ in _parse_sse(ev_b))


@pytest.mark.asyncio
async def test_ttl_expiration_and_disabled_env_force_fresh_execution(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = 0

    async def fake_dispatch(**kwargs):
        nonlocal calls
        calls += 1
        return {"orchestrated": True, "result": {"call": calls}, "formatted_response": "fresh"}

    with patch("engine.unified_chat_core.dispatch_chat_to_orchestrator", side_effect=fake_dispatch):
        with patch("engine.unified_chat_core.AgentRunStore.save_run", AsyncMock()):
            monkeypatch.setenv("CHAT_STUDY_CACHE_TTL_SECONDS", "10")
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]
            # Fast-forward time past 10s TTL
            future = time.time() + 25.0
            with patch("api.semantic_cache.time.time", return_value=future):
                with patch("api.chat_stream.time.time", return_value=future):
                    _ = [
                        ev
                        async for ev in chat_stream._study_intent_event_stream(
                            prompt="run load flow",
                            context=_ctx(),
                            study_type="load_flow",
                            requires_approval=False,
                            system_data=_sample_system(),
                        )
                    ]
            # Setting TTL=0 disables caching cleanly
            monkeypatch.setenv("CHAT_STUDY_CACHE_TTL_SECONDS", "0")
            _ = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=_ctx(),
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=_sample_system(),
                )
            ]

    assert calls == 3


@pytest.mark.asyncio
async def test_free_form_chat_and_approval_gated_studies_never_use_study_cache():
    """Rule G7: free-form chat and dual-control approval workflows must never cache."""
    # 1. Approval-gated study (e.g. protection / requires_approval=True) skips cache
    approval_calls = 0

    async def fake_dispatch(**kwargs):
        nonlocal approval_calls
        approval_calls += 1
        return {"orchestrated": True, "result": {"ok": True}, "formatted_response": "base lf"}

    with patch("engine.unified_chat_core.dispatch_chat_to_orchestrator", side_effect=fake_dispatch):
        with patch("engine.unified_chat_core.AgentRunStore.save_run", AsyncMock()):
            with patch(
                "engine.unified_chat_core.AgentRunStore.create_pending_approval_for_step",
                AsyncMock(return_value="act-1"),
            ):
                for _ in range(2):
                    ev = [
                        x
                        async for x in chat_stream._study_intent_event_stream(
                            prompt="coordinate relay",
                            context=_ctx(),
                            study_type="protection_coordination",
                            requires_approval=True,
                            system_data=_sample_system(),
                        )
                    ]
                    assert not any(e == "cache_hit" for e, _ in _parse_sse(ev))

    assert approval_calls == 2

    # 2. Free-form LLM chat never emits cache_hit or populates study cache
    msgs = [chat_stream.ChatMessageIn(role="user", content="Explain Ohm's law")]
    cfg = chat_stream.ProviderConfig(
        id="openai",
        model="gpt-4o",
        api_key="sk-freeform-test-1234",
        base_url="https://api.openai.com/v1",
    )
    llm_calls = 0

    async def fake_adapter(client, provider_cfg, body):
        nonlocal llm_calls
        llm_calls += 1
        yield f"V=IR #{llm_calls}"

    with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": fake_adapter}):
        with patch("api.chat_stream._build_http_client") as mock_client:
            mock_client.return_value.__aenter__ = AsyncMock()
            mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
            for _ in range(2):
                ev_chat = [ev async for ev in chat_stream._chat_event_stream("sess-free", msgs, cfg)]
                assert not any(e == "cache_hit" for e, _ in _parse_sse(ev_chat))

    assert llm_calls == 2
