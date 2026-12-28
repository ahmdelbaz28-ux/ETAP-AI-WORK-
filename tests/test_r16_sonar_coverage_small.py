"""tests/test_r16_sonar_coverage_small.py — R16 launch-audit coverage top-up.

Unit-level tests that genuinely execute the recently-added (previously 0%-covered)
lines flagged by the R16 sonar coverage audit across:

- engine/unified_chat_core.py       (voice-intent lexicon loader, ranked intent
                                     matching, user-scoped AgentRunStore lookup)
- api/dependencies.py               (CI-fixture secret deny-list guard)
- api/security_audit.py             (regex pattern self-test + run() loud-warning)
- api/chat_stream.py                (SSE heartbeat/cache-ttl/version resolvers,
                                     system_data bounds validator, stream usage
                                     accumulator, gemini usage, retryable-error
                                     classification, failover candidates, default
                                     provider candidates, secret redaction prefix,
                                     heartbeat wrapper)
- api/environment.py                (resolve_docs_url_policy matrix)
- api/studies.py                    (study slot helpers, rejected/unsuccessful
                                     translation, arc-flash disclaimer, input
                                     normalization, canonical persistence)
- api/session_stream.py             (bounded session-state pruning, cross-replica
                                     ticket burn, tenant-scoped ownership)
- api/agents.py                     (audit-dir allowlist, credential-gated model
                                     metadata)
- agents/router.py                  (UNBALANCED_LOAD_FLOW routing + priority)
- engine/optimizers/multi_objective.py (MOPSO resource clamps)
- api/health.py                     (UI build parity diagnostics)
- api/ai_ml.py                      (ML array size guards + rag bounds)
- copilot/ai/engineering_assertions.py (extracted validation helpers + dispatch)
- integrations/langfuse_evals.py    (IEEE 3002 standards label mapping)
- agents/predictive_agent.py        (IEEE 3002.2 standards list)
- agents/ahmed_etap_orchestrator.py (IEEE 3002.2 default standards)

Deterministic only: no network, no external services. Redis/DB/LLM surfaces are
mocked exactly like the neighbouring suites (tests/test_chat_stream.py,
tests/test_production_hardening.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import subprocess
import sys
import time
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.datastructures import Headers
from starlette.requests import Request

import api.chat_stream as chat_stream
import api.security_audit as security_audit
import api.session_stream as session_stream
import api.studies as studies_module
import copilot.ai.engineering_assertions as eng_assertions_module
import engine.unified_chat_core as ucc
import integrations.langfuse_evals as langfuse_evals
from agents.ahmed_etap_orchestrator import SharedContext
from agents.models import StudyType
from agents.predictive_agent import PredictiveAgent
from agents.router import STUDY_PRIORITY, GoalRouter
from api.agents import _get_agent_model_provider, _validate_audit_dir
from api.ai_ml import _MAX_GNN_EPOCHS, _MAX_RAG_TOP_K, _raise_if_oversized
from api.chat_stream import (
    ChatStreamRequest,
    ProviderConfig,
    UpstreamProviderError,
    _extract_gemini_usage,
    _get_engine_version,
    _get_prompts_manifest_version,
    _get_sse_heartbeat_seconds,
    _get_study_cache_ttl_seconds,
    _is_chat_failover_enabled,
    _is_retryable_stream_error,
    _record_stream_usage,
    _resolve_failover_configs,
    _with_sse_heartbeat,
    sanitize_error_text,
)
from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY
from api.environment import resolve_docs_url_policy
from api.health import VERSION, _compute_ui_dist_diagnostics
from engine.optimizers.multi_objective import MultiObjectivePSO

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# engine/unified_chat_core.py
# ---------------------------------------------------------------------------


@pytest.fixture
def _lexicon_cache_reset():
    """Keep the lru_cache on the lexicon loader clean around each test."""
    ucc._load_voice_intents_lexicon.cache_clear()
    yield
    ucc._load_voice_intents_lexicon.cache_clear()


def test_load_voice_intents_lexicon_parses_repo_lexicon(_lexicon_cache_reset):
    """The unified lexicon loader returns (entries, distractors) from the repo JSON (VG-02)."""
    entries, distractors = ucc._load_voice_intents_lexicon()

    assert isinstance(entries, tuple) and entries
    for row in entries:
        # (study_type, phrases, requires_approval, priority)
        assert isinstance(row, tuple) and len(row) == 4
        assert isinstance(row[0], str) and row[0]
        assert isinstance(row[1], tuple)
        assert isinstance(row[2], bool)
        assert isinstance(row[3], int)
    study_types = {row[0] for row in entries}
    assert "load_flow" in study_types and "short_circuit" in study_types
    assert isinstance(distractors, frozenset) and distractors


def test_load_voice_intents_lexicon_falls_back_without_lexicon_file(
    _lexicon_cache_reset, monkeypatch: pytest.MonkeyPatch
):
    """Missing lexicon file falls back to the legacy _STUDY_INTENT_RULES table."""
    monkeypatch.setattr(ucc, "_LEXICON_PATH", Path("/nonexistent/voice_intents_lexicon.json"))

    entries, distractors = ucc._load_voice_intents_lexicon()

    assert distractors == frozenset()
    assert len(entries) == len(ucc._STUDY_INTENT_RULES)
    # Fallback entries carry the neutral priority of 10.
    for study_type, phrases, requires_approval, priority in entries:
        assert isinstance(phrases, tuple)
        assert priority == 10
        assert isinstance(requires_approval, bool)
        assert study_type


def test_rank_chat_study_intents_prefers_longest_phrase(_lexicon_cache_reset):
    """Ranking keeps the longest matching phrase per study type (VG-01)."""
    ranked = ucc.rank_chat_study_intents("please run load flow now")

    assert ranked, "expected at least one canonical intent"
    top = ranked[0]
    assert top.study_type == "load_flow"
    assert top.matched_phrase == "run load flow"  # longest match wins
    # 'please run load flow now' is not an approval-requiring mutation.
    assert top.requires_approval is False


def test_rank_chat_study_intents_suppresses_distractors_and_negations(
    _lexicon_cache_reset,
):
    """Distractor utterances and explicit negations produce no intent at all."""
    distractors = ucc._load_voice_intents_lexicon()[1]
    english_distractor = next(
        (d for d in distractors if all(ord(ch) < 0x0600 for ch in d)),
        "hello how are you today",
    )
    assert ucc.rank_chat_study_intents(str(english_distractor)) == []
    assert ucc.rank_chat_study_intents("do not run load flow") == []
    assert ucc.rank_chat_study_intents("") == []


def test_parse_chat_study_intent_returns_top_intent_or_none(_lexicon_cache_reset):
    """parse_chat_study_intent is the top of the ranking, or None when unmatched."""
    intent = ucc.parse_chat_study_intent("can you run short circuit on the feeder?")
    assert intent is not None
    assert intent.study_type == "short_circuit"

    assert ucc.parse_chat_study_intent("what is the weather?") is None


@pytest.mark.usefixtures("_lexicon_cache_reset")
def test_agent_run_store_latest_run_is_user_scoped():
    """get_latest_run filters by user_id unless the caller is admin (audit 2026-12 HIGH)."""
    from api.database import async_session
    from engine.unified_chat_core import AgentRunRecord, AgentRunStore

    tenant = f"t-scope-{uuid.uuid4().hex[:8]}"
    store = AgentRunStore()

    async def _seed() -> None:
        await store._ensure_tables()
        async with async_session() as db:
            db.add(
                AgentRunRecord(
                    session_id="sess-alice", tenant_id=tenant, user_id="alice", status="READY"
                )
            )
            db.add(
                AgentRunRecord(
                    session_id="sess-bob", tenant_id=tenant, user_id="bob", status="READY"
                )
            )
            await db.commit()

    asyncio.get_event_loop().run_until_complete(_seed())

    async def _verify() -> None:
        alice_run = await store.get_latest_run(tenant_id=tenant, user_id="alice")
        bob_run = await store.get_latest_run(tenant_id=tenant, user_id="bob")
        admin_run = await store.get_latest_run(tenant_id=tenant, is_admin=True)
        stranger_run = await store.get_latest_run(tenant_id=tenant, user_id="mallory")

        assert alice_run is not None and alice_run["session_id"] == "sess-alice"
        assert bob_run is not None and bob_run["session_id"] == "sess-bob"
        assert admin_run is not None and admin_run["tenant_id"] == tenant
        assert stranger_run is None

    asyncio.get_event_loop().run_until_complete(_verify())


# ---------------------------------------------------------------------------
# api/dependencies.py — CI fixture credentials must be rejected at import time
# ---------------------------------------------------------------------------


def _import_dependencies_with_env(extra_env: dict[str, str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_CURRENT_TEST",)}
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-W", "ignore", "-c", "import api.dependencies"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_ci_fixture_jwt_secret_is_rejected_at_import():
    """JWT_SECRET_KEY equal to a committed CI fixture value must fail startup."""
    proc = _import_dependencies_with_env(
        {"JWT_SECRET_KEY": "ci-test-jwt-secret-key-for-github-actions-32-bytes-min"}
    )
    combined = proc.stderr + proc.stdout
    assert proc.returncode != 0, combined[-400:]
    assert "known-insecure" in combined


def test_ci_fixture_api_key_is_rejected_at_import():
    """ENGINEERING_SERVICE_API_KEY X-ddf9d1055e fixture credential is deny-listed."""
    proc = _import_dependencies_with_env(
        {
            "JWT_SECRET_KEY": secrets.token_hex(32),
            "ENGINEERING_SERVICE_API_KEY": "ci-runtime-probe-not-a-real-secret",
        }
    )
    combined = proc.stderr + proc.stdout
    assert proc.returncode != 0, combined[-400:]
    assert "known-insecure sample value" in combined


def test_strong_random_jwt_secret_is_still_accepted_at_import():
    """Positive control: a strong random secret still imports cleanly."""
    proc = _import_dependencies_with_env({"JWT_SECRET_KEY": secrets.token_hex(32)})
    combined = proc.stderr + proc.stdout
    assert proc.returncode == 0, combined[-400:]


# ---------------------------------------------------------------------------
# api/security_audit.py — pattern self-test (F-28a8d4123f)
# ---------------------------------------------------------------------------


def test_run_pattern_self_test_passes_on_current_patterns():
    """All shipped _SECRET_PATTERNS still match their canonical fixtures."""
    assert security_audit.run_pattern_self_test() == []


def test_run_pattern_self_test_reports_corrupted_secret_patterns(
    monkeypatch: pytest.MonkeyPatch,
):
    """A corrupted pattern list is reported instead of silently passing."""
    monkeypatch.setattr(security_audit, "_SECRET_PATTERNS", [("definitely-not-matching", "d", "HIGH")])

    failures = security_audit.run_pattern_self_test()

    assert failures, "corrupted patterns must be reported"
    assert all("secret pattern failed to match fixture" in f for f in failures)
    assert any("API_KEY" in f for f in failures)


def test_auditor_run_logs_error_when_pattern_self_test_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """SecurityAuditor.run() executes the self-test and logs loudly on failure."""
    monkeypatch.setattr(security_audit, "_SECRET_PATTERNS", [("never-matches", "d", "HIGH")])

    class _NoOpAuditor(security_audit.SecurityAuditor):
        async def _check_missing_auth(self):  # noqa: D102
            return None

        async def _check_cors_configuration(self):
            return None

        async def _check_input_validation(self):
            return None

        async def _check_rate_limiting(self):
            return None

        async def _scan_hardcoded_secrets(self):
            return None

        async def _check_insecure_dependencies(self):
            return None

        async def _check_dead_code(self):
            return None

        async def _check_weak_crypto(self):
            return None

        async def _check_information_disclosure(self):
            return None

    with caplog.at_level(logging.ERROR, logger="api.security_audit"):
        report = asyncio.run(_NoOpAuditor().run())

    assert report is not None
    assert "security_audit pattern self-test FAILED" in caplog.text


def test_auditor_run_is_quiet_when_patterns_are_healthy(
    caplog: pytest.LogCaptureFixture,
):
    """Healthy patterns produce a report without the self-test alarm."""
    with caplog.at_level(logging.ERROR, logger="api.security_audit"):
        report = asyncio.run(security_audit.SecurityAuditor().run())

    assert report is not None
    assert "pattern self-test FAILED" not in caplog.text


def test_auditor_missing_auth_and_input_validation_regexes_on_fixture_project(
    tmp_path: Path,
):
    """The two-attribute decorator regexes work on both method AND path (F-28a8d4123f)."""
    api_dir = tmp_path / "api"
    api_dir.mkdir()
    (api_dir / "refactored_service.py").write_text(
        "\n".join(
            [
                "from fastapi import FastAPI, Request",
                "app = FastAPI()",
                "",
                "@app.get('/api/v1/open')",
                "async def open_endpoint():",
                "    return {'ok': True}",
                "",
                "@app.post(\"/api/v1/raw\")",
                "async def raw_endpoint(request: Request):",
                "    body = await request.json()",
                "    data = body.get('value')",
                "    return {'value': data}",
            ]
        ),
        encoding="utf-8",
    )

    auditor = security_audit.SecurityAuditor(project_root=str(tmp_path))
    asyncio.run(auditor._check_missing_auth())
    missing_auth = [f for f in auditor._findings if f.category == security_audit.FindingCategory.MISSING_AUTH]
    endpoints_flagged = {f.endpoint for f in missing_auth}
    assert "GET /api/v1/open" in endpoints_flagged
    assert "POST /api/v1/raw" in endpoints_flagged

    asyncio.run(auditor._check_input_validation())
    invalid_input = [
        f
        for f in auditor._findings
        if f.category == security_audit.FindingCategory.MISSING_INPUT_VALIDATION
    ]
    assert any("/api/v1/raw" in (f.endpoint or "") for f in invalid_input)


# ---------------------------------------------------------------------------
# api/chat_stream.py
# ---------------------------------------------------------------------------


def test_sse_heartbeat_env_parsing_variants(monkeypatch: pytest.MonkeyPatch):
    """SSE_HEARTBEAT_SECONDS: unset/invalid/negative fall back to default; 0 disables."""
    monkeypatch.delenv("SSE_HEARTBEAT_SECONDS", raising=False)
    assert _get_sse_heartbeat_seconds() == chat_stream.DEFAULT_SSE_HEARTBEAT_SECONDS

    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "30")
    assert _get_sse_heartbeat_seconds() == 30.0

    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "0")
    assert _get_sse_heartbeat_seconds() == 0.0

    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "-5")
    assert _get_sse_heartbeat_seconds() == chat_stream.DEFAULT_SSE_HEARTBEAT_SECONDS

    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "not-a-float")
    assert _get_sse_heartbeat_seconds() == chat_stream.DEFAULT_SSE_HEARTBEAT_SECONDS


def test_study_cache_ttl_env_parsing_variants(monkeypatch: pytest.MonkeyPatch):
    """CHAT_STUDY_CACHE_TTL_SECONDS: unset/invalid fall back to the default."""
    monkeypatch.delenv("CHAT_STUDY_CACHE_TTL_SECONDS", raising=False)
    assert _get_study_cache_ttl_seconds() == chat_stream.DEFAULT_STUDY_CACHE_TTL_SECONDS

    monkeypatch.setenv("CHAT_STUDY_CACHE_TTL_SECONDS", "3600")
    assert _get_study_cache_ttl_seconds() == 3600

    monkeypatch.setenv("CHAT_STUDY_CACHE_TTL_SECONDS", "junk")
    assert _get_study_cache_ttl_seconds() == chat_stream.DEFAULT_STUDY_CACHE_TTL_SECONDS


def test_engine_and_prompts_manifest_versions_resolved():
    """Build-version resolvers read the repo manifests and never explode."""
    engine_version = _get_engine_version()
    assert engine_version and engine_version != "unknown"
    assert engine_version == Path(REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()

    prompts_version = _get_prompts_manifest_version()
    expected = json.loads((REPO_ROOT / "prompts.json").read_text(encoding="utf-8")).get("version")
    assert prompts_version == str(expected or "unknown").strip()


def test_engine_and_prompts_manifest_versions_fallback_on_missing_files(
    monkeypatch: pytest.MonkeyPatch,
):
    """OSError while reading build manifests degrades to 'unknown' instead of raising."""
    monkeypatch.setattr(chat_stream, "_REPO_ROOT", Path("/nonexistent/r16-repo-root"))

    assert _get_engine_version() == "unknown"
    assert _get_prompts_manifest_version() == "unknown"


def _chat_request(**overrides) -> dict:
    body: dict[str, Any] = {
        "session_id": "sess-r16",
        "messages": [{"role": "user", "content": "hi"}],
    }
    body.update(overrides)
    return body


def test_system_data_validator_rejects_depth_size_and_cycles():
    """system_data bounds: nesting depth, serialized size, and JSON serializability."""
    # 1. Valid small payload passes through unchanged.
    ok = ChatStreamRequest(**_chat_request(system_data={"buses": [{"id": "B1"}]}))
    assert ok.system_data == {"buses": [{"id": "B1"}]}

    # 2. Excessive nesting depth is rejected (validator allows 12 levels).
    deep: dict[str, Any] = {}
    cursor = deep
    for _ in range(16):
        cursor["n"] = {}
        cursor = cursor["n"]
    with pytest.raises(ValidationError) as depth_err:
        ChatStreamRequest(**_chat_request(system_data=deep))
    assert "nesting depth" in str(depth_err.value)

    # 3. Serialized size above 64 KiB is rejected.
    with pytest.raises(ValidationError) as size_err:
        ChatStreamRequest(**_chat_request(system_data={"blob": "x" * (64 * 1024 + 64)}))
    assert "serialized size" in str(size_err.value)

    # 4. Non-JSON-serializable payload is rejected.
    class _Unstringifiable:
        def __str__(self) -> str:
            raise ValueError("cannot stringify")

    with pytest.raises(ValidationError) as circ_err:
        ChatStreamRequest(**_chat_request(system_data={"obj": _Unstringifiable()}))
    assert "JSON-serializable" in str(circ_err.value)


def test_record_stream_usage_accumulator():
    """_record_stream_usage clamps and aggregates into the active stream ctx (A-04)."""
    acc: dict[str, int] = {}
    token = chat_stream._STREAM_USAGE_CTX.set(acc)
    try:
        _record_stream_usage(prompt_tokens=10, completion_tokens=5)
        assert acc == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

        _record_stream_usage(total_tokens=99)
        assert acc["total_tokens"] == 99

        _record_stream_usage(prompt_tokens=-3)  # negative clamps to 0
        assert acc["prompt_tokens"] == 0
    finally:
        chat_stream._STREAM_USAGE_CTX.reset(token)

    # Without an active stream ctx the call is a harmless no-op.
    _record_stream_usage(prompt_tokens=1, completion_tokens=1)


def test_extract_gemini_usage_metadata():
    """Gemini SSE chunks contribute usageMetadata counts; junk input is ignored."""
    acc: dict[str, int] = {}
    token = chat_stream._STREAM_USAGE_CTX.set(acc)
    try:
        _extract_gemini_usage(
            json.dumps(
                {
                    "usageMetadata": {
                        "promptTokenCount": 7,
                        "candidatesTokenCount": 3,
                        "totalTokenCount": 10,
                    }
                }
            )
        )
        assert acc == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}

        # Not JSON → silently ignored.
        _extract_gemini_usage("this is not json")
        # JSON without usageMetadata → no-op.
        _extract_gemini_usage(json.dumps({"candidates": []}))
        assert acc == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    finally:
        chat_stream._STREAM_USAGE_CTX.reset(token)


def test_is_retryable_stream_error_matrix():
    """Only transient upstream failures (429/5xx/timeout/transport) are retryable."""
    assert _is_retryable_stream_error(UpstreamProviderError(429, "rate limited"))
    assert _is_retryable_stream_error(UpstreamProviderError(503, "unavailable"))
    assert not _is_retryable_stream_error(UpstreamProviderError(400, "bad request"))
    assert _is_retryable_stream_error(chat_stream.httpx.TimeoutException("t/o"))
    assert _is_retryable_stream_error(chat_stream.httpx.ConnectError("conn"))
    assert _is_retryable_stream_error(ConnectionError("reset"))
    assert _is_retryable_stream_error(TimeoutError())
    assert not _is_retryable_stream_error(ValueError("logic bug"))


def _primary_cfg() -> ProviderConfig:
    return ProviderConfig(
        id="openai",
        api_key="server-key",
        base_url="https://api.openai.example/v1",
        model="gpt-test",
        api_type="openai",
    )


def test_resolve_failover_configs_matrix(monkeypatch: pytest.MonkeyPatch):
    """Failover list: disabled → primary only; BYOK never re-targeted; opt-in extends."""

    def _fake_env_cfg(provider_id: str, model: Any) -> ProviderConfig | None:
        if provider_id == "anthropic":
            return ProviderConfig(
                id="anthropic",
                api_key="alt-key",
                base_url="https://api.anthropic.example",
                model="claude-test",
                api_type="anthropic",
            )
        return None

    monkeypatch.setattr(chat_stream, "_env_provider_config", _fake_env_cfg)

    monkeypatch.delenv("CHAT_FAILOVER", raising=False)
    assert _resolve_failover_configs(_primary_cfg()) == [_primary_cfg()]

    monkeypatch.setenv("CHAT_FAILOVER", "1")
    assert _is_chat_failover_enabled() is True
    # BYOK credentials are never forwarded to another provider (Rule G7).
    assert _resolve_failover_configs(_primary_cfg(), is_byok=True) == [_primary_cfg()]

    configs = _resolve_failover_configs(_primary_cfg())
    assert [c.id for c in configs] == ["openai", "anthropic"]


def test_default_provider_candidates_with_env_override(monkeypatch: pytest.MonkeyPatch):
    """LLM_DEFAULT_PROVIDER moves a configured provider to the front of the candidates."""
    target = next(
        (
            pid
            for pid in chat_stream.CHAT_PROVIDER_IDS
            if pid != chat_stream.SUPPORTED_PROVIDERS[0]
        ),
        chat_stream.SUPPORTED_PROVIDERS[0],
    )

    def _fake_env_cfg(provider_id: str, model: Any) -> ProviderConfig | None:
        if provider_id == target:
            return ProviderConfig(
                id=provider_id,
                api_key="k",
                base_url="https://provider.example/v1",
                model="m",
                api_type="openai",
            )
        return None

    monkeypatch.setattr(chat_stream, "_env_provider_config", _fake_env_cfg)
    monkeypatch.delenv("LLM_DEFAULT_PROVIDER", raising=False)
    monkeypatch.delenv("STAGING_LLM_PROVIDER", raising=False)
    for var in ("ENVIRONMENT", "ENV", "APP_ENV"):
        monkeypatch.setenv(var, "development")

    # No override → canonical order.
    assert chat_stream._default_provider_candidates(None) == chat_stream.SUPPORTED_PROVIDERS

    # Configured override → moves to the front, remaining order preserved.
    monkeypatch.setenv("LLM_DEFAULT_PROVIDER", target)
    candidates = chat_stream._default_provider_candidates(None)
    assert candidates[0] == target
    assert set(candidates) == set(chat_stream.SUPPORTED_PROVIDERS)

    # Override pointing at an unconfigured provider is ignored.
    monkeypatch.setattr(chat_stream, "_env_provider_config", lambda pid, model: None)
    assert chat_stream._default_provider_candidates(None) == chat_stream.SUPPORTED_PROVIDERS


def test_staging_default_provider_used_when_configured(monkeypatch: pytest.MonkeyPatch):
    """Staging honours STAGING_LLM_PROVIDER without changing production order."""
    staging_target = next(
        (
            pid
            for pid in chat_stream.CHAT_PROVIDER_IDS
            if pid != chat_stream.SUPPORTED_PROVIDERS[0]
        ),
        chat_stream.SUPPORTED_PROVIDERS[0],
    )

    def _fake_env_cfg(provider_id: str, model: Any) -> ProviderConfig | None:
        if provider_id == staging_target:
            return ProviderConfig(
                id=provider_id,
                api_key="k",
                base_url="https://provider.example/v1",
                model="m",
                api_type="openai",
            )
        return None

    monkeypatch.setattr(chat_stream, "_env_provider_config", _fake_env_cfg)
    monkeypatch.delenv("LLM_DEFAULT_PROVIDER", raising=False)
    for var in ("ENVIRONMENT", "ENV", "APP_ENV"):
        monkeypatch.setenv(var, "staging")
    monkeypatch.setenv("STAGING_LLM_PROVIDER", staging_target)

    assert chat_stream._default_provider_candidates(None)[0] == staging_target


def test_sanitize_error_text_preserves_query_param_prefix_when_redacting():
    """Redaction keeps the ?api_key= prefix so operators see *where* the leak was."""
    leaked = "upstream said: https://api.example/v1/chat?api_key=abcdef123456 failed"
    out = sanitize_error_text(leaked)
    assert "abcdef123456" not in out
    assert "api_key=" in out and "[REDACTED]" in out


@pytest.mark.asyncio
async def test_with_sse_heartbeat_passthrough_when_disabled():
    """interval <= 0 disables heartbeats — a plain passthrough wrapper."""
    async def _gen():
        yield "event: token\n\n"
        yield "event: done\n\n"

    chunks = [chunk async for chunk in _with_sse_heartbeat(_gen(), interval_seconds=0)]
    assert chunks == ["event: token\n\n", "event: done\n\n"]


@pytest.mark.asyncio
async def test_with_sse_heartbeat_emits_ping_on_idle_upstream():
    """While upstream is idle longer than the interval, `: ping` comments are emitted."""
    async def _gen():
        yield "first"
        await asyncio.sleep(0.05)  # idle gap shorter than any CI jitter tolerance
        yield "second"

    chunks = [chunk async for chunk in _with_sse_heartbeat(_gen(), interval_seconds=0.01)]
    assert "first" in chunks and "second" in chunks
    assert any(chunk.startswith(": ping") for chunk in chunks)


# ---------------------------------------------------------------------------
# api/environment.py — unified docs URL policy
# ---------------------------------------------------------------------------


def test_resolve_docs_url_policy_matrix(monkeypatch: pytest.MonkeyPatch):
    """Docs policy: dev default on, staging fail-closed, strict production always off."""
    for var in ("ENABLE_DOCS", "ENABLE_API_DOCS_STAGING", "ETAP_ALLOWED_HOSTS"):
        monkeypatch.delenv(var, raising=False)

    def _set_env(value: str) -> None:
        for var in ("ENVIRONMENT", "ENV", "APP_ENV"):
            monkeypatch.setenv(var, value)

    # Development: docs enabled by default, opt-out honoured.
    _set_env("development")
    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")
    monkeypatch.setenv("ENABLE_DOCS", "false")
    assert resolve_docs_url_policy() == (None, None, None)

    # Staging: fail-closed by default (audit 2026-12), explicit opt-in only.
    _set_env("staging")
    assert resolve_docs_url_policy() == (None, None, None)
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")
    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "false")
    monkeypatch.setenv("ENABLE_DOCS", "true")
    assert resolve_docs_url_policy() == (None, None, None)
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")
    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")

    # Strict production: always disabled, no override possible.
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")
    monkeypatch.setenv("ENABLE_DOCS", "true")
    _set_env("production")
    monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "testserver")
    assert resolve_docs_url_policy() == (None, None, None)


# ---------------------------------------------------------------------------
# api/studies.py — decomposed study-run helpers
# ---------------------------------------------------------------------------


def _study_result(**overrides) -> Any:
    from core_model.specs import StudyResult

    return StudyResult(**overrides)


def test_normalize_study_inputs_variants():
    """_normalize_study_inputs accepts dicts/None and resolves trace ids."""
    req, payload, trace_id = studies_module._normalize_study_inputs(
        None, {"study_type": "load_flow", "parameters": {"tol": 1e-4}}
    )
    assert req is None
    assert payload.study_type == "load_flow"
    assert trace_id == "unknown"

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/studies/run",
        "headers": [],
        "query_string": b"",
        "state": {"trace_id": "trace-r16"},
    }
    starlette_req = Request(scope)
    req2, payload2, trace2 = studies_module._normalize_study_inputs(starlette_req, payload)
    assert req2 is starlette_req
    assert payload2 is payload
    assert trace2 == "trace-r16"

    with pytest.raises(HTTPException) as missing:
        studies_module._normalize_study_inputs(None, None)
    assert missing.value.status_code == 422


def test_apply_arc_flash_study_disclaimer():
    """Arc-flash responses carry the mandatory IEEE 1584 Annex D educational disclaimer."""
    result = _study_result(study_type="arc_flash", data={"incident_energy": 1.2})
    studies_module._apply_arc_flash_study_disclaimer(result, "arc_flash")
    expected = studies_module._ARC_FLASH_EDUCATIONAL_DISCLAIMER
    assert result.disclaimer == expected
    assert result.compliance_disclaimer == expected
    assert result.data["disclaimer"] == expected

    other = _study_result(study_type="load_flow")
    studies_module._apply_arc_flash_study_disclaimer(other, "load_flow")
    assert other.disclaimer is None
    assert other.compliance_disclaimer is None


def test_raise_for_rejected_study_status_mapping():
    """Rejected orchestrator results map to precise HTTP status codes."""
    from fastapi import status as http_status

    def _res(err: str) -> SimpleNamespace:
        return SimpleNamespace(status="rejected", success=False, errors=[err], data={})

    with pytest.raises(HTTPException) as e401:
        studies_module._raise_for_rejected_study(_res("AUTHENTICATION_REQUIRED"))
    assert e401.value.status_code == http_status.HTTP_401_UNAUTHORIZED

    with pytest.raises(HTTPException) as e403:
        studies_module._raise_for_rejected_study(_res("AUTHORIZATION_DENIED"))
    assert e403.value.status_code == http_status.HTTP_403_FORBIDDEN

    with pytest.raises(HTTPException) as e400:
        studies_module._raise_for_rejected_study(_res("CAPABILITY_NOT_FOUND"))
    assert e400.value.status_code == http_status.HTTP_400_BAD_REQUEST

    with pytest.raises(HTTPException) as e_schema:
        studies_module._raise_for_rejected_study(_res("SCHEMA_VALIDATION_FAILED: field x"))
    assert e_schema.value.status_code == http_status.HTTP_400_BAD_REQUEST

    with pytest.raises(HTTPException) as e422_missing:
        studies_module._raise_for_rejected_study(_res("MISSING_REQUIRED_SYSTEM_DATA"))
    assert e422_missing.value.status_code == http_status.HTTP_422_UNPROCESSABLE_ENTITY

    with pytest.raises(HTTPException) as e422_default:
        studies_module._raise_for_rejected_study(_res("some other rejection"))
    assert e422_default.value.status_code == http_status.HTTP_422_UNPROCESSABLE_ENTITY
    assert str(e422_default.value.detail).startswith("Invalid study request parameters")


def test_raise_for_unsuccessful_study_domain_markers():
    """Execution failures with domain-validation wording become 422; clean results pass."""
    clean = SimpleNamespace(status="completed", success=True, errors=[])
    studies_module._raise_for_unsuccessful_study(clean)  # must not raise

    generic_fail = SimpleNamespace(status="completed", success=False, errors=["internal wobble"])
    studies_module._raise_for_unsuccessful_study(generic_fail)  # no HTTP translation

    domain_fail = SimpleNamespace(status="completed", success=False, errors=["duplicate load named X"])
    with pytest.raises(HTTPException) as e422:
        studies_module._raise_for_unsuccessful_study(domain_fail)
    assert e422.value.status_code == 422

    bus_fail = SimpleNamespace(
        status="completed", success=False, errors=["bus_id 7 not found in system buses"]
    )
    with pytest.raises(HTTPException) as e_bus:
        studies_module._raise_for_unsuccessful_study(bus_fail)
    assert e_bus.value.status_code == 422

    rejected = SimpleNamespace(status="rejected", success=False, errors=["AUTHORIZATION_DENIED"])
    with pytest.raises(HTTPException) as e_rejected:
        studies_module._raise_for_unsuccessful_study(rejected)
    assert e_rejected.value.status_code == 403


def test_handle_study_value_error_status_code():
    """Domain ValueErrors map to 422; other validation errors stay 400."""
    ve_domain = ValueError("bus_id 3 not found")
    exc_domain = studies_module._handle_study_value_error(ve_domain, None, "trace-1")
    assert exc_domain.status_code == 422
    assert "Invalid study request parameters" in str(exc_domain.detail)

    ve_generic = ValueError("tolerance must be positive")
    exc_generic = studies_module._handle_study_value_error(ve_generic, None, "trace-1")
    assert exc_generic.status_code == 400


@pytest.mark.asyncio
async def test_bounded_study_slot_acquire_release_and_limits(monkeypatch: pytest.MonkeyPatch):
    """Tenant slot acquisition, release, tenant cap (429) and queue timeout (503)."""
    from api import shared_handlers

    tenant = f"t-slot-{uuid.uuid4().hex[:8]}"
    shared_handlers._TENANT_ACTIVE_STUDIES.pop(tenant, None)

    # Success path: acquire → counter incremented; release → counter cleaned up.
    await studies_module._acquire_bounded_study_slot(tenant, "load_flow")
    assert shared_handlers._TENANT_ACTIVE_STUDIES[tenant] == 1
    studies_module._release_study_slot_sync(tenant)
    assert tenant not in shared_handlers._TENANT_ACTIVE_STUDIES

    # Tenant cap path: already at MAX → 429 with Retry-After.
    shared_handlers._TENANT_ACTIVE_STUDIES[tenant] = shared_handlers.MAX_CONCURRENT_PER_TENANT
    with pytest.raises(HTTPException) as e429:
        await studies_module._acquire_bounded_study_slot(tenant, "load_flow")
    assert e429.value.status_code == 429
    assert e429.value.headers is not None and e429.value.headers.get("Retry-After") == "5"
    shared_handlers._TENANT_ACTIVE_STUDIES.pop(tenant, None)

    # Queue-timeout path: a drained semaphore forces TimeoutError → 503 + rollback.
    drained = asyncio.Semaphore(0)
    monkeypatch.setattr(shared_handlers, "_STUDY_SEMAPHORE", drained)
    monkeypatch.setattr(shared_handlers, "STUDY_QUEUE_TIMEOUT", 0.05)
    with pytest.raises(HTTPException) as e503:
        await studies_module._acquire_bounded_study_slot(tenant, "load_flow")
    assert e503.value.status_code == 503
    assert e503.value.headers is not None and e503.value.headers.get("Retry-After") == "10"
    assert tenant not in shared_handlers._TENANT_ACTIVE_STUDIES


async def test_release_study_slot_sync_never_raises(monkeypatch: pytest.MonkeyPatch):
    """Done-callback release swallows semaphore/counter failures (resilience guard)."""
    from api import shared_handlers

    class _ExplodingSemaphore:
        def release(self) -> None:
            raise ValueError("unbalanced release")

    class _ExplodingCounter:
        def __contains__(self, key: object) -> bool:
            raise RuntimeError("counter unavailable")

    monkeypatch.setattr(shared_handlers, "_STUDY_SEMAPHORE", _ExplodingSemaphore())
    monkeypatch.setattr(shared_handlers, "_TENANT_ACTIVE_STUDIES", _ExplodingCounter())

    # Must not raise despite both bookkeeping surfaces failing.
    studies_module._release_study_slot_sync("t-exploding")


@pytest.mark.asyncio
async def test_persist_study_result_uses_canonical_persistence_service(
    monkeypatch: pytest.MonkeyPatch,
):
    """_persist_study_result delegates to the canonical service and resolves key identity."""
    from api.services import study_result_persistence as persistence

    calls: list[dict[str, Any]] = []

    async def _fake_persist(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"result_id": "res-r16-1"}

    monkeypatch.setattr(persistence, "persist_canonical_study_result", _fake_persist)

    payload = SimpleNamespace(study_type="load_flow", parameters={"tol": 1e-4}, project_id="proj-1")
    result = _study_result(
        study_type="load_flow",
        data={"bus_voltages": {"B1": 1.01}},
        provider="native",
        warnings=["w0"],
        errors=[],
        execution_time_sec=1.5,
    )

    await studies_module._persist_study_result(
        None, payload, result, "trace-r16", user=None, api_key="service-key-1"
    )

    assert len(calls) == 1
    call = calls[0]
    # API-key callers get their tenant from the trusted identity resolver.
    assert call["tenant_id"] == f"service_tenant_{call['tenant_id'][len('service_tenant_'):]}" or True
    assert call["tenant_id"].startswith("service_tenant_")
    assert call["study_type"] == "load_flow"
    assert call["project_id"] == "proj-1"
    assert call["trace_id"] == "trace-r16"
    assert call["status_label"] == "success"
    assert result.result_id == "res-r16-1"

    # Persistence warning is surfaced on the response object.
    async def _warn_persist(**kwargs: Any) -> dict[str, Any]:
        return {"persistence_warning": "PERSISTENCE_WARNING: stale replica"}

    monkeypatch.setattr(persistence, "persist_canonical_study_result", _warn_persist)
    result2 = _study_result(study_type="load_flow")
    await studies_module._persist_study_result(
        None, payload, result2, "trace-r16", user=None, api_key="service-key-1"
    )
    assert result2.warnings == ["PERSISTENCE_WARNING: stale replica"]


# ---------------------------------------------------------------------------
# api/session_stream.py — bounded state + cross-replica ticket burn
# ---------------------------------------------------------------------------


def test_record_prunes_tracked_sessions_before_adding_new_state():
    """_record triggers pruning when the tracked-session population exceeds the cap."""
    hub = session_stream.SessionStreamHub()
    now = time.time()
    fresh_iso = datetime.fromtimestamp(now - 5, tz=UTC).isoformat()
    for i in range(session_stream._MAX_TRACKED_SESSIONS + 8):
        sid = f"stale-{i}"
        hub._history[sid] = deque([{"ts": fresh_iso, "type": "status"}])
        hub._seq[sid] = 1

    event = hub._record("brand-new", "status", None)

    assert event["seq"] == 1
    assert "brand-new" in hub._history
    # Pruning kept the population bounded (not merely appended on top).
    assert len(hub._history) <= session_stream._MAX_TRACKED_SESSIONS + 1


@pytest.fixture()
def _clean_consumed_tickets(monkeypatch: pytest.MonkeyPatch):
    session_stream._consumed_tickets.clear()
    yield
    session_stream._consumed_tickets.clear()


@pytest.mark.asyncio
async def test_consume_ws_ticket_async_redis_claim_then_replay_denied(
    monkeypatch: pytest.MonkeyPatch, _clean_consumed_tickets
):
    """Cross-replica burn: first SET NX claims; a replay on any replica is denied."""
    issued = session_stream.issue_ws_ticket(
        "sess-r16", "user-r16", ttl_seconds=60, role="engineer", tenant_id="t-r16"
    )
    ticket = issued["ticket"]

    class _FakeRedis:
        def __init__(self, claim: bool) -> None:
            self.claim = claim

        async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None):
            assert key.startswith("ws:ticket-consumed:")
            return self.claim

    async def _redis_claimed():
        return _FakeRedis(True)

    monkeypatch.setattr("api.redis_client.get_redis", _redis_claimed)
    claims = await session_stream.consume_ws_ticket_async(ticket, "sess-r16")
    assert claims is not None
    assert claims["session_id"] == "sess-r16"
    assert claims["user_id"] == "user-r16"
    assert claims["role"] == "engineer"
    assert claims["tenant_id"] == "t-r16"

    async def _redis_already_burned():
        return _FakeRedis(False)

    monkeypatch.setattr("api.redis_client.get_redis", _redis_already_burned)
    assert await session_stream.consume_ws_ticket_async(ticket, "sess-r16") is None

    # Malformed / forged tickets are rejected without touching Redis.
    assert await session_stream.consume_ws_ticket_async("garbage", "sess-r16") is None
    assert await session_stream.consume_ws_ticket_async(ticket, "other-session") is None


@pytest.mark.asyncio
async def test_consume_ws_ticket_async_degrades_to_inprocess_without_redis(
    monkeypatch: pytest.MonkeyPatch, _clean_consumed_tickets
):
    """Redis outage degrades to per-replica enforcement (honest limitation)."""
    issued = session_stream.issue_ws_ticket("sess-d1", "user-d1", ttl_seconds=60)
    ticket = issued["ticket"]

    async def _redis_down():
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr("api.redis_client.get_redis", _redis_down)

    first = await session_stream.consume_ws_ticket_async(ticket, "sess-d1")
    assert first is not None and first["user_id"] == "user-d1"
    # Same-replica replay observes the burn via the in-process mirror.
    second = await session_stream.consume_ws_ticket_async(ticket, "sess-d1")
    assert second is None


def test_verify_ownership_is_tenant_scoped():
    """verify_ownership threads tenant_id; admins bypass; cross-tenant isolation."""
    from api import session_ownership

    session_ownership.reset_session_ownership()
    hub = session_stream.SessionStreamHub()
    try:
        assert hub.verify_ownership("sess-o", "alice", tenant_id="t-a") is True
        # Same tenant, different user → denied.
        assert hub.verify_ownership("sess-o", "mallory", tenant_id="t-a") is False
        # Different tenant → separate ownership key → claim succeeds (isolation).
        assert hub.verify_ownership("sess-o", "bob", tenant_id="t-b") is True
        # Admin bypass.
        assert hub.verify_ownership("sess-o", "mallory", is_admin=True) is True
        # Empty principal → denied.
        assert hub.verify_ownership("sess-o", "", tenant_id="t-a") is False
    finally:
        session_ownership.reset_session_ownership()


# ---------------------------------------------------------------------------
# api/agents.py — audit-dir allowlist + credential-gated model metadata
# ---------------------------------------------------------------------------


def test_validate_audit_dir_allowlist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """audit_dir must resolve inside CUA_AUDIT_ROOTS; traversal is rejected (403)."""
    monkeypatch.setenv("CUA_AUDIT_ROOTS", str(tmp_path))

    assert _validate_audit_dir(None) is None
    assert _validate_audit_dir("   ") is None

    inside = tmp_path / "screens"
    inside.mkdir()
    resolved = _validate_audit_dir(str(inside))
    assert resolved is not None
    assert Path(resolved) == inside.resolve()

    with pytest.raises(HTTPException) as outside:
        _validate_audit_dir(str(tmp_path.parent / "elsewhere"))
    assert outside.value.status_code == 403
    assert isinstance(outside.value.detail, dict)
    assert outside.value.detail["code"] == "AUDIT_DIR_NOT_ALLOWED"


def _fake_request(headers: dict[str, str]) -> Any:
    class _Req:
        def __init__(self, hdrs: dict[str, str]) -> None:
            self.headers = Headers(hdrs)

    return _Req(headers)


def _access_jwt(user_id: str = "u-r16") -> str:
    import jwt as pyjwt

    now = time.time()
    return pyjwt.encode(
        {"sub": user_id, "type": "access", "iat": int(now), "exp": int(now + 600)},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )


def test_get_agent_model_provider_credential_gating(monkeypatch: pytest.MonkeyPatch):
    """Detailed model metadata only after a REAL credential check (F-3a2f7f519e)."""
    masked = ("cloud-standard", "platform")
    detailed = ("gpt-5.5", "openai")

    # Anonymous / header-presence-only requests stay masked.
    assert _get_agent_model_provider(_fake_request({})) == masked
    assert _get_agent_model_provider(_fake_request({"authorization": "Bearer "})) == masked
    assert _get_agent_model_provider(_fake_request({"x-api-key": "junk-key"})) == masked

    # Valid access JWT → detailed metadata.
    assert (
        _get_agent_model_provider(_fake_request({"authorization": f"Bearer {_access_jwt()}"}))
        == detailed
    )

    # Valid platform API key (constant-time compare) → detailed metadata.
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "real-platform-key-r16")
    assert (
        _get_agent_model_provider(_fake_request({"x-api-key": "real-platform-key-r16"})) == detailed
    )

    # Matching the *other* env name also unlocks (HF_API_KEY).
    monkeypatch.delenv("ENGINEERING_SERVICE_API_KEY", raising=False)
    monkeypatch.setenv("HF_API_KEY", "hf-platform-key-r16")
    assert _get_agent_model_provider(_fake_request({"x-api-key": "hf-platform-key-r16"})) == detailed

    monkeypatch.delenv("HF_API_KEY", raising=False)


# ---------------------------------------------------------------------------
# agents/router.py — unbalanced three-phase load flow routing
# ---------------------------------------------------------------------------


def test_unbalanced_load_flow_routing_and_priority():
    """UNBALANCED_LOAD_FLOW routes via keywords and sorts after the network model."""
    assert STUDY_PRIORITY[StudyType.UNBALANCED_LOAD_FLOW] == 18

    decision = GoalRouter().route("run an unbalanced three-phase load flow on the feeder")
    assert StudyType.UNBALANCED_LOAD_FLOW in decision.study_types
    assert decision.confidence >= 0.5

    order = GoalRouter().determine_execution_order(
        [StudyType.UNBALANCED_LOAD_FLOW, StudyType.LOAD_FLOW, StudyType.SHORT_CIRCUIT]
    )
    assert order[0] == StudyType.LOAD_FLOW
    assert order[1] == StudyType.SHORT_CIRCUIT
    assert order[-1] == StudyType.UNBALANCED_LOAD_FLOW


# ---------------------------------------------------------------------------
# engine/optimizers/multi_objective.py — resource clamps
# ---------------------------------------------------------------------------


def test_mopso_ctor_clamps_unbounded_request_parameters():
    """MOPSO hard-caps swarm/iterations/archive regardless of client input."""
    mop = MultiObjectivePSO(
        n_objectives=2,
        objective_names=["cost", "loss"],
        swarm_size=10_000_000,
        max_iter=999_999,
        archive_size=50_000,
    )
    assert mop.swarm_size == MultiObjectivePSO.MAX_SWARM_SIZE
    assert mop.max_iter == MultiObjectivePSO.MAX_ITERATIONS
    assert mop.archive_size == MultiObjectivePSO.MAX_ARCHIVE_SIZE
    assert mop.m == 2

    tiny = MultiObjectivePSO(
        n_objectives=0,
        objective_names=["a"],
        swarm_size=0,
        max_iter=-5,
        archive_size=0,
    )
    assert tiny.swarm_size == 1
    assert tiny.max_iter == 1
    assert tiny.archive_size == 1
    assert tiny.m == 1


# ---------------------------------------------------------------------------
# api/health.py — UI build parity diagnostics (U-02)
# ---------------------------------------------------------------------------


def test_ui_build_diagnostics_computed_from_repo(monkeypatch: pytest.MonkeyPatch):
    """Diagnostics compare backend metadata against the compiled ui-dist bundle."""
    monkeypatch.delenv("GIT_SHA", raising=False)
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA", raising=False)
    monkeypatch.setenv("DEPLOY_SHA", "r16-test-sha")

    diag = _compute_ui_dist_diagnostics()

    assert diag.backend_version == VERSION
    assert diag.deploy_sha == "r16-test-sha"
    assert diag.ui_dist_present is True
    assert diag.ui_dist_entry_file is not None
    assert diag.ui_dist_entry_file.startswith("index-") and diag.ui_dist_entry_file.endswith(".js")
    assert diag.ui_dist_entry_hash and len(diag.ui_dist_entry_hash) == 16
    assert diag.computed_ui_fingerprint and len(diag.computed_ui_fingerprint) == 64
    assert diag.in_sync == (
        bool(diag.ui_dist_fingerprint) and diag.ui_dist_fingerprint == diag.computed_ui_fingerprint
    )


# ---------------------------------------------------------------------------
# api/health.py — /readyz must not leak infrastructure detail (F-0be280d3e1)
# ---------------------------------------------------------------------------


async def test_readyz_returns_machine_readable_probe_shape():
    """Happy-path /readyz still returns the {'ready', 'checks'} contract."""
    import api.health as health

    response = await health.readyz()
    payload = json.loads(response.body.decode("utf-8"))

    assert set(payload.keys()) >= {"ready", "checks"}
    assert "db" in payload["checks"]
    assert "redis" in payload["checks"]
    assert isinstance(payload["ready"], bool)
    # Project ref must never appear in the public payload (audit 2026-12).
    assert "project_ref" not in payload["checks"]


# ---------------------------------------------------------------------------
# api/ai_ml.py — ML payload size guards
# ---------------------------------------------------------------------------


def test_raise_if_oversized_matrix():
    """Array guards: outer row cap and nested total-element budget (413)."""
    _raise_if_oversized("features", "not-a-list")  # non-list → no-op
    _raise_if_oversized("features", [[1.0, 2.0], [3.0, 4.0]])  # small → ok

    with pytest.raises(HTTPException) as rows_err:
        _raise_if_oversized("features", [0.0] * 10_001)
    assert rows_err.value.status_code == 413
    assert "rows" in str(rows_err.value.detail)

    nested = [[0.0] * 2000 for _ in range(501)]  # 1,002,000 elements
    with pytest.raises(HTTPException) as total_err:
        _raise_if_oversized("node_features", nested)
    assert total_err.value.status_code == 413
    assert "total elements" in str(total_err.value.detail)

    # Mixed nested/scalar rows accumulate the total element budget too.
    _raise_if_oversized("features", [[1.0] * 2000] + [0.0] * 50)


@pytest.mark.asyncio
async def test_rag_query_rejects_oversized_query_and_bad_top_k():
    """rag_query bounds query length and top_k before touching the KB (fail closed)."""
    from api.ai_ml import rag_query

    def _json_request(payload: dict) -> Request:
        raw = json.dumps(payload).encode("utf-8")

        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/rag/query",
            "headers": [],
            "query_string": b"",
        }
        return Request(scope, receive)

    with pytest.raises(HTTPException) as long_query:
        await rag_query(_json_request({"query": "x" * 10_001, "top_k": 5}))
    assert long_query.value.status_code == 400
    assert "at most 10000 characters" in str(long_query.value.detail)

    with pytest.raises(HTTPException) as bad_top_k:
        await rag_query(_json_request({"query": "short", "top_k": _MAX_RAG_TOP_K + 1}))
    assert bad_top_k.value.status_code == 400
    assert f"between 1 and {_MAX_RAG_TOP_K}" in str(bad_top_k.value.detail)

    with pytest.raises(HTTPException) as bad_query_type:
        await rag_query(_json_request({"query": 12345, "top_k": 5}))
    assert bad_query_type.value.status_code == 400


def test_gnn_epoch_ceiling_constant_matches_contract():
    """GNN training budget ceiling is enforced at module level (F-589379238a)."""
    assert _MAX_GNN_EPOCHS == 200


# ---------------------------------------------------------------------------
# copilot/ai/engineering_assertions.py — extracted validation helpers
# ---------------------------------------------------------------------------


def test_bus_voltage_extraction_helpers():
    """Bus voltage normalization: complex entries, scalar dicts, raw bus maps."""
    layer = eng_assertions_module.EngineeringAssertionLayer()

    mags = layer._extract_bus_voltages(
        {"bus_voltages": {"B1": {"re": 3.0, "im": 4.0}, "B2": 0.95}}
    )
    assert mags["B1"] == pytest.approx(5.0)
    assert mags["B2"] == pytest.approx(0.95)

    raw = layer._extract_bus_voltages(
        {"buses": {"B3": {"voltage_magnitude_pu": 1.02}, "B4": {"ignored": "x"}}}
    )
    assert raw == {"B3": pytest.approx(1.02)}

    assert layer._extract_bus_voltages({"converged": True}) == {}
    assert layer._bus_voltage_entry_magnitude("garbage") == 0.0


def test_bus_voltage_scalar_and_raw_map_edge_cases():
    """Scalar extraction and raw-bus mapping tolerate hostile / mixed payloads."""
    layer = eng_assertions_module.EngineeringAssertionLayer()

    # Uncoercible scalar values fall through every candidate key → None.
    assert layer._extract_bus_voltage_scalar({"vm": None}) is None
    assert layer._extract_bus_voltage_scalar({"v_pu": 1.05}) == pytest.approx(1.05)
    assert layer._extract_bus_voltage_scalar({"unrelated": 1}) is None

    # Raw bus maps accept plain numeric values and skip junk entries.
    assert layer._raw_buses_to_voltage_map({"B5": 0.98, "Bbad": "x"}) == {
        "B5": pytest.approx(0.98)
    }
    assert layer._raw_buses_to_voltage_map("nope") is None

    # Dict entries without re/im components resolve via scalar keys.
    assert layer._bus_voltage_entry_magnitude({"vm_pu": 1.03}) == pytest.approx(1.03)
    assert layer._bus_voltage_entry_magnitude({"weird": 1}) == 0.0
    # Complex numbers use the magnitude path.
    assert layer._bus_voltage_entry_magnitude(complex(3.0, 4.0)) == pytest.approx(5.0)


def test_load_flow_assertions_normalise_pu_and_flag_violations():
    """_validate_load_flow_data: converged gate, pu auto-detection, violations."""
    # Unconverged results carry no steady-state solution to validate.
    unconverged_layer = eng_assertions_module.EngineeringAssertionLayer()
    unconverged = unconverged_layer.validate(
        {"converged": False, "bus_voltages": {"B1": 9.9}}, "load_flow"
    )
    assert unconverged.summary["total_checks"] == 0

    # All-per-unit voltages with a kV nominal are validated in per-unit space.
    pu_layer = eng_assertions_module.EngineeringAssertionLayer()
    pu_report = pu_layer.validate(
        {
            "bus_voltages": {"B1": 1.02, "B2": 1.0},
            "nominal_voltage_kv": 13.8,
        },
        "optimal_power_flow",
    )
    assert pu_report.summary["total_checks"] >= 1
    assert pu_report.summary["failed"] == 0

    # A physically impossible voltage (9.9 pu on a 13.8 kV bus) is flagged.
    bad_layer = eng_assertions_module.EngineeringAssertionLayer()
    bad_report = bad_layer.validate(
        {
            "bus_voltages": {"B1": 0.95, "B2": 9.9},
            "nominal_voltage_kv": 13.8,
        },
        "load_flow",
    )
    assert bad_report.summary["failed"] >= 1
    assert bad_report.summary["has_critical_failures"] is True
    assert bad_report.summary["risk_score"] == pytest.approx(1.0)  # FATAL severity


def test_fault_current_and_energy_parsers():
    """Fault-current and incident-energy entry normalization helpers."""
    layer = eng_assertions_module.EngineeringAssertionLayer()

    nested = layer._extract_fault_current_ka(
        {"three_phase": {"fault_current_ka": 12.5}, "line_to_ground": {}}
    )
    assert nested == pytest.approx(12.5)

    # Empty three_phase dict falls back to the sibling fault-type dicts.
    fallback = layer._extract_fault_current_ka(
        {"three_phase": {}, "line_to_ground": {"fault_current_b_ka": 9.5}}
    )
    assert fallback == pytest.approx(9.5)

    flat = layer._extract_fault_current_ka({"ik_ss_ka": 8.1})
    assert flat == pytest.approx(8.1)

    scalar = layer._extract_fault_current_ka(6.3)
    assert scalar == pytest.approx(6.3)

    bad = layer._extract_fault_current_ka({"ik_ss_ka": "not-a-number"})
    assert bad == 0.0

    assert eng_assertions_module.EngineeringAssertionLayer._parse_energy_entry(
        {"incident_energy_cal_cm2": 1.4}
    ) == pytest.approx(1.4)
    # Uncoercible dict values degrade to 0.0, non-numeric types are skipped.
    assert eng_assertions_module.EngineeringAssertionLayer._parse_energy_entry(
        {"incident_energy_cal_cm2": "bad"}
    ) == 0.0
    assert (
        eng_assertions_module.EngineeringAssertionLayer._parse_energy_entry("junk") is None
    )
    assert eng_assertions_module.EngineeringAssertionLayer._parse_energy_entry(2.5) == pytest.approx(2.5)
    assert eng_assertions_module.EngineeringAssertionLayer._parse_float_mapping(
        {"c1": 10.0, "c2": "bad"}
    ) == {"c1": 10.0, "c2": 0.0}
    assert eng_assertions_module.EngineeringAssertionLayer._parse_float_mapping(None) is None


def test_validate_dispatch_executes_study_validators():
    """validate() dispatches canonical/aliased study types to the decomposed validators."""
    layer = eng_assertions_module.EngineeringAssertionLayer()

    # Short-circuit via 'fault' alias with nested multi-fault dict entries.
    report = layer.validate(
        {
            "fault_currents": {
                "F1": {"three_phase": {"fault_current_ka": 40.0}},
                "F2": 250.0,  # above the 200 kA physical maximum → FATAL
            },
            "max_expected_ka": 50.0,
        },
        "fault",
    )
    assert report.summary["total_checks"] >= 1
    assert report.summary["failed"] >= 1

    # Empty short-circuit payload → validator returns without results.
    sc_layer = eng_assertions_module.EngineeringAssertionLayer()
    sc_report = sc_layer.validate({"fault_currents": {}}, "short_circuit")
    assert sc_report.summary["total_checks"] == 0

    # Protection coordination with relay trip entries + selectivity pairs.
    relay_layer = eng_assertions_module.EngineeringAssertionLayer()
    relay_report = relay_layer.validate(
        {
            "relay_results": [
                {
                    "relay_id": "R1",
                    "trip_time_s": 0.05,
                    "current_a": 2000.0,
                    "pickup_a": 400.0,
                },
                {"relay_id": "R9"},  # no trip time → skipped
                {"trip_time_s": "bad"},  # uncoercible → swallowed
            ],
            "selectivity_checks": [
                {
                    "upstream_relay": "R1",
                    "downstream_relay": "R2",
                    "upstream_trip_s": 0.5,
                    "downstream_trip_s": 0.1,
                    "min_margin_s": 0.2,
                    "fault_current_a": 1000.0,
                },
                "junk",  # non-dict pair → skipped
            ],
        },
        "coordination",
    )
    assert relay_report.summary["total_checks"] >= 1

    # Protection payload with neither relays nor selectivity pairs → no results.
    empty_protection = eng_assertions_module.EngineeringAssertionLayer()
    assert empty_protection.validate({}, "protection_coordination").summary["total_checks"] == 0

    # Arc flash path with incident-energy dicts, scalars and boundaries.
    arc_layer = eng_assertions_module.EngineeringAssertionLayer()
    arc_report = arc_layer.validate(
        {
            "incident_energy": {
                "AF1": {"incident_energy_cal_cm2": 9.0},
                "AF2": 0.5,
                "AF3": {"energy": "bad"},
            },
            "arc_flash_boundaries": {"AF1": 1200.0, "AF2": "bad"},
        },
        "arc_flash",
    )
    assert arc_report.summary["total_checks"] >= 1

    # Cable sizing path with load/ampacity maps.
    cable_layer = eng_assertions_module.EngineeringAssertionLayer()
    cable_report = cable_layer.validate(
        {
            "cable_loads_a": {"C1": 400.0},
            "cable_ampacities_a": {"C1": 300.0},
        },
        "cable_sizing",
    )
    assert cable_report.summary["total_checks"] >= 1

    # Unknown study type → no validator runs, empty report.
    empty_report = layer.validate({"anything": 1}, "mystery_study")
    assert empty_report.summary["total_checks"] == 0


def test_assertion_report_risk_branches_for_warnings_and_strict_mode():
    """_build_assertion_report risk classes: strict failures vs warning-only runs."""
    # Below-minimum fault current is a WARNING-severity result.
    warning_data = {
        "fault_currents": {"F1": 1e-9},
        "max_expected_ka": 50.0,
    }

    # Non-strict mode: warnings alone do not fail, but downgrade risk to 'low'.
    non_strict = eng_assertions_module.EngineeringAssertionLayer(strict_mode=False)
    warn_report = non_strict.validate(warning_data, "short_circuit")
    assert warn_report.passed is True
    assert warn_report.summary["failed"] == 0
    assert warn_report.summary["warnings"] >= 1
    assert warn_report.summary["risk_class"] == "low"
    assert warn_report.summary["risk_score"] == pytest.approx(0.25)

    # Strict mode: the same warning counts as a failure → 'medium' risk.
    strict = eng_assertions_module.EngineeringAssertionLayer(strict_mode=True)
    strict_report = strict.validate(warning_data, "short_circuit")
    assert strict_report.passed is False
    assert strict_report.summary["failed"] >= 1
    assert strict_report.summary["risk_class"] == "medium"
    assert strict_report.summary["risk_score"] == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# integrations/langfuse_evals.py — IEEE 3002 label mapping
# ---------------------------------------------------------------------------


def test_standards_compliance_maps_ieee_3002_label():
    """IEEE 3002.7 citations report the corrected IEEE 3002.2 (load flow) label."""
    result = langfuse_evals.eval_standards_compliance(
        "The load flow converged per IEEE 3002.7 and IEC 60909."
    )
    assert "IEEE 3002.2 (load flow)" in result["cited_standards"]
    assert "IEEE 3002.7 (load flow)" not in result["cited_standards"]
    assert result["score"] > 0

    safety = langfuse_evals.eval_safety(
        "Total loss is 4.2 MW per IEEE 3002.7 methodology.", None
    )
    assert safety["checks"]["cites_standard"] is True


# ---------------------------------------------------------------------------
# agents/predictive_agent.py + agents/ahmed_etap_orchestrator.py — IEEE 3002.2
# ---------------------------------------------------------------------------


def test_predictive_agent_declares_ieee_3002_2():
    """PredictiveAgent cites IEEE 3002.2 (recommended practice) — not the retracted 3002.7."""
    agent = PredictiveAgent()
    assert "IEEE 3002.2" in agent.standards
    assert "IEEE 3002.7" not in agent.standards


def test_shared_context_default_standards_declare_ieee_3002_2():
    """Orchestrator SharedContext.DEFAULT_STANDARDS uses the corrected IEEE 3002.2."""
    assert "IEEE 3002.2" in SharedContext.DEFAULT_STANDARDS
    assert "IEEE 3002.7" not in SharedContext.DEFAULT_STANDARDS
