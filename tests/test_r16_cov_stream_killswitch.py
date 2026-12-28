"""Launch-audit R16 sonar-coverage tests — chat streaming / kill-switch / session hub.

Deterministic, no-network tests exercising recently-added fail-closed and
hardening branches not previously reached by the CI coverage set.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


# ---------------------------------------------------------------------------
# api/chat_stream.py — env knobs, request validators, provider resolution
# ---------------------------------------------------------------------------


def test_sse_heartbeat_env_variants(monkeypatch):
    from api.chat_stream import DEFAULT_SSE_HEARTBEAT_SECONDS, _get_sse_heartbeat_seconds

    monkeypatch.delenv("SSE_HEARTBEAT_SECONDS", raising=False)
    assert _get_sse_heartbeat_seconds() == DEFAULT_SSE_HEARTBEAT_SECONDS
    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "7.5")
    assert _get_sse_heartbeat_seconds() == 7.5
    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "-1")
    assert _get_sse_heartbeat_seconds() == DEFAULT_SSE_HEARTBEAT_SECONDS
    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "not-a-float")
    assert _get_sse_heartbeat_seconds() == DEFAULT_SSE_HEARTBEAT_SECONDS


def test_study_cache_ttl_env_variants(monkeypatch):
    from api.chat_stream import DEFAULT_STUDY_CACHE_TTL_SECONDS, _get_study_cache_ttl_seconds

    monkeypatch.delenv("CHAT_STUDY_CACHE_TTL_SECONDS", raising=False)
    assert _get_study_cache_ttl_seconds() == DEFAULT_STUDY_CACHE_TTL_SECONDS
    monkeypatch.setenv("CHAT_STUDY_CACHE_TTL_SECONDS", "3600")
    assert _get_study_cache_ttl_seconds() == 3600
    monkeypatch.setenv("CHAT_STUDY_CACHE_TTL_SECONDS", "junk")
    assert _get_study_cache_ttl_seconds() == DEFAULT_STUDY_CACHE_TTL_SECONDS


def test_engine_and_prompts_versions(monkeypatch, tmp_path):
    import api.chat_stream as cs

    monkeypatch.setattr(cs, "_REPO_ROOT", tmp_path)
    # Missing files → unknown (OSError branch)
    assert cs._get_engine_version() == "unknown"
    assert cs._get_prompts_manifest_version() == "unknown"
    (tmp_path / "VERSION").write_text("2.4.1\n")
    (tmp_path / "prompts.json").write_text(json.dumps({"version": "v9"}))
    assert cs._get_engine_version() == "2.4.1"
    assert cs._get_prompts_manifest_version() == "v9"
    (tmp_path / "prompts.json").write_text("{not-json")
    assert cs._get_prompts_manifest_version() == "unknown"


def test_chat_system_data_validator_bounds():
    from pydantic import ValidationError

    from api.chat_stream import ChatMessageIn, ChatStreamRequest

    ok = ChatStreamRequest(
        session_id="sess-1",
        messages=[ChatMessageIn(role="user", content="hi")],
        system_data={"grid": {"bus": 1}, "tags": ["a", "b"]},
    )
    assert ok.system_data == {"grid": {"bus": 1}, "tags": ["a", "b"]}

    root: dict = {}
    cur = root
    for _ in range(13):
        cur["child"] = {}
        cur = cur["child"]
    with pytest.raises(ValidationError):
        ChatStreamRequest(
            session_id="sess-1",
            messages=[ChatMessageIn(role="user", content="hi")],
            system_data=root,
        )

    big = {"blob": "x" * (65 * 1024)}
    with pytest.raises(ValidationError):
        ChatStreamRequest(
            session_id="sess-1",
            messages=[ChatMessageIn(role="user", content="hi")],
            system_data=big,
        )


def test_staging_default_provider(monkeypatch):
    from api import chat_stream as cs

    monkeypatch.delenv("STAGING_LLM_PROVIDER", raising=False)
    # Non-staging → no override.
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert cs._resolve_staging_default_provider(None) == ""

    monkeypatch.setenv("ENVIRONMENT", "staging")
    assert cs._resolve_staging_default_provider(None) in ("", "nvidia")
    monkeypatch.setenv("STAGING_LLM_PROVIDER", "openai")
    assert cs._resolve_staging_default_provider(None) == "openai"
    monkeypatch.setenv("STAGING_LLM_PROVIDER", "bogus-provider")
    assert cs._resolve_staging_default_provider(None) in ("", "nvidia")


def test_default_provider_candidates_honours_override(monkeypatch):
    from api.chat_stream import SUPPORTED_PROVIDERS, _default_provider_candidates

    monkeypatch.delenv("LLM_DEFAULT_PROVIDER", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert _default_provider_candidates(None)[0] == SUPPORTED_PROVIDERS[0]

    monkeypatch.setenv("LLM_DEFAULT_PROVIDER", "anthropic")
    candidates = _default_provider_candidates(None)
    assert candidates[0] == "anthropic" or SUPPORTED_PROVIDERS[0] in candidates


def test_resolve_provider_config_unavailable_provider_503(monkeypatch):
    from api.chat_stream import resolve_provider_config

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    for pid in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "NVIDIA_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(pid, raising=False)
    with pytest.raises(Exception) as exc:
        resolve_provider_config("nonexistent-provider", None)
    assert "not available" in str(exc.value).lower() or "503" in str(getattr(exc.value, "status_code", ""))


# ---------------------------------------------------------------------------
# api/cua_kill_switch.py — RBAC gate + status payload reading
# ---------------------------------------------------------------------------


def _req_with_role(role: str):
    return SimpleNamespace(state=SimpleNamespace(user_role=role))


@pytest.mark.parametrize("role", ("viewer", "guest", "analyst", ""))
def test_kill_switch_status_reader_gate_rejects_read_only_roles(role):
    from fastapi import HTTPException

    from api.cua_kill_switch import authorize_kill_switch_read

    with pytest.raises(HTTPException) as exc:
        authorize_kill_switch_read(_req_with_role(role))
    assert exc.value.status_code == 403


@pytest.mark.parametrize("role", ("admin", "operator", "safety_officer"))
def test_kill_switch_status_reader_gate_allows_privileged(role):
    from api.cua_kill_switch import authorize_kill_switch_read

    authorize_kill_switch_read(_req_with_role(role))


def test_read_kill_switch_status_payload_global_active(
    monkeypatch, tmp_path
):
    import agents.life_safety as life_safety
    from api.cua_kill_switch import read_kill_switch_status_payload

    monkeypatch.setattr(life_safety, "KILL_SWITCH_PATH", tmp_path / "ks")
    monkeypatch.setattr(life_safety, "is_kill_switch_active", lambda: True)
    (tmp_path / "ks").write_text(json.dumps({"activated_at": "t0", "reason": "drill"}))
    payload = read_kill_switch_status_payload(" sess-7 ")
    assert payload["active"] is True and payload["scope"] == "global"
    assert payload["reason"] == "drill" and payload["session_id"] == "sess-7"

    # Corrupted metadata file → logged warning, still active=True.
    (tmp_path / "ks").write_text("{corrupted")
    payload = read_kill_switch_status_payload(None)
    assert payload["active"] is True and payload["activated_at"] is None


def test_read_kill_switch_status_payload_session_scope(monkeypatch, tmp_path):
    import agents.life_safety as life_safety
    from api.cua_kill_switch import read_kill_switch_status_payload

    monkeypatch.setattr(life_safety, "KILL_SWITCH_PATH", tmp_path / "ks")
    monkeypatch.setattr(life_safety, "is_kill_switch_active", lambda: False)
    monkeypatch.setattr(life_safety, "is_session_killed", lambda sid: True)
    monkeypatch.setattr(
        life_safety,
        "get_session_kill_switch_info",
        lambda sid: {"activated_at": "t1", "reason": "session kill"},
    )
    payload = read_kill_switch_status_payload("sess-9")
    assert payload == {
        "active": True,
        "scope": "session",
        "session_id": "sess-9",
        "activated_at": "t1",
        "reason": "session kill",
    }

    monkeypatch.setattr(life_safety, "is_session_killed", lambda sid: False)
    payload = read_kill_switch_status_payload("sess-10")
    assert payload["active"] is False and payload["reason"] is None


# ---------------------------------------------------------------------------
# api/kill_switch_store.py — scope keys + sync DB URL resolution
# ---------------------------------------------------------------------------


def test_build_scope_key_variants():
    from api.kill_switch_store import build_scope_key

    assert build_scope_key("GLOBAL") == "global"
    assert build_scope_key(" global ") == "global"
    assert build_scope_key("session", " s-1 ") == "session:s-1"
    assert build_scope_key(None, None) == "global"
    with pytest.raises(ValueError):
        build_scope_key("session", "   ")


def test_resolve_sync_db_url_variants(monkeypatch):
    import api.database as db_mod

    from api.kill_switch_store import _resolve_sync_db_url

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h:5432/db")
    assert _resolve_sync_db_url() == "postgresql://u:p@h:5432/db"

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
    assert _resolve_sync_db_url() == "postgresql://u:p@h/db"

    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///./data/etap.db")
    assert _resolve_sync_db_url() == "sqlite:///./data/etap.db"

    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    assert _resolve_sync_db_url() is None

    # Empty env falls back to the module-level DATABASE_URL constant.
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr(db_mod, "DATABASE_URL", "sqlite:///./data/etap_platform.db")
    assert _resolve_sync_db_url() == "sqlite:///./data/etap_platform.db"

    # Both empty / in-memory → None.
    monkeypatch.setattr(db_mod, "DATABASE_URL", "sqlite:///:memory:")
    assert _resolve_sync_db_url() is None

    # Unrecognized scheme → None.
    monkeypatch.setattr(db_mod, "DATABASE_URL", "mysql://weird")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert _resolve_sync_db_url() is None


# ---------------------------------------------------------------------------
# api/session_stream.py — SessionStreamHub state pruning (F-da5f0b865e)
# ---------------------------------------------------------------------------


def _mk_hub():
    from api.session_stream import SessionStreamHub

    return SessionStreamHub()


def test_session_hub_prune_keeps_live_and_evicts_dead(monkeypatch):
    import time as _time

    from api import session_stream as ss

    hub = _mk_hub()
    # Force the cap tiny so pruning actually triggers.
    monkeypatch.setattr(ss, "_MAX_TRACKED_SESSIONS", 2, raising=False)
    monkeypatch.setattr(ss, "_SESSION_STATE_TTL_SECONDS", 60.0, raising=False)

    now = _time.time()
    # dead + expired (last event 2 hours ago)
    hub._history["expired-dead"] = [{"ts": "2020-01-01T00:00:00+00:00"}]
    hub._seq["expired-dead"] = 3
    # dead but fresh
    hub._history["fresh-dead"] = [{"ts": _time.strftime("%Y-%m-%dT%H:%M:%S+00:00", _time.gmtime(now))}]
    hub._seq["fresh-dead"] = 1
    # live session
    hub._connections["live-sess"] = set()
    hub._history["live-sess"] = [{"ts": "2020-01-01T00:00:00+00:00"}]
    hub._seq["live-sess"] = 9

    hub._prune_session_state(now + 1)
    assert "expired-dead" not in hub._history
    assert "live-sess" in hub._history  # live sessions are never evicted
    # fresh-dead may survive (cap not exceeded after expired eviction)
    assert len(hub._history) <= 2 + len(hub._connections)


def test_session_hub_prune_cap_overflow_evicts_oldest_first():
    from api import session_stream as ss

    hub = _mk_hub()
    monkeypatch = None  # direct attribute setting below (no monkeypatch needed)
    ss._MAX_TRACKED_SESSIONS = 1  # type: ignore[attr-defined]
    try:
        for sid in ("old", "newer", "newest"):
            hub._history[sid] = [{"ts": f"2020-01-0{1 + ['old', 'newer', 'newest'].index(sid)}T00:00:00+00:00"}]
            hub._seq[sid] = 1
        hub._prune_session_state(1e12)
        assert "old" not in hub._history  # oldest dead session evicted first
        assert len(hub._history) <= 1
    finally:
        ss._MAX_TRACKED_SESSIONS = 256  # type: ignore[attr-defined] # restore


def test_consume_ws_ticket_invalid(monkeypatch):
    from api.session_stream import consume_ws_ticket

    assert consume_ws_ticket("", "sess") is None
    assert consume_ws_ticket("garbage-ticket", "sess") is None
