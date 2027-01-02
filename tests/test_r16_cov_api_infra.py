"""
tests/test_r16_cov_api_infra.py
-------------------------------
Targeted coverage for recently-added API-infrastructure lines
(git diff cc7f1a9d5^..HEAD) that the CI test set does not yet execute:

  api/auth.py, api/client_ip.py, api/session_ownership.py, api/health.py,
  api/security_headers.py, engine/resilience.py, api/agent_executor.py,
  api/data_import.py, api/study_versions.py, api/shared_handlers.py,
  api/security_audit.py, api/environment.py, engine/unified_chat_core.py

All tests are deterministic, offline (no network) and mock DB/Redis/LLM
seams exactly like tests/test_production_hardening.py and
tests/test_auth_credential_security.py do.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


class _FakeRequest:
    """Minimal stand-in for starlette.requests.Request."""

    def __init__(self, headers: dict | None = None, client_host: str | None = "127.0.0.1"):
        self.headers = headers or {}
        self.client = SimpleNamespace(host=client_host) if client_host is not None else None


class _FakeResult:
    """Mimic SQLAlchemy Result for scalar_one_or_none()-style consumption."""

    def __init__(self, scalar=None, row=None):
        self._scalar = scalar
        self._row = row

    def scalar_one_or_none(self):
        return self._scalar

    def fetchone(self):
        return self._row

    def scalars(self):
        return SimpleNamespace(all=lambda: [])


class _FakeDB:
    """Scripted async DB: pops one result per execute() call, in order."""

    def __init__(self, results):
        self._results = list(results)
        self.added: list = []
        self.flushes = 0

    async def execute(self, _stmt):
        r = self._results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        self.flushes += 1

    async def refresh(self, _obj):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None


class _FakeRedis:
    """Scripted async Redis adapter for session_ownership seams."""

    def __init__(self, *, set_results=None, get_value=None, raise_on_plain_set=False):
        # set_results: values returned per successive set() call (cycled)
        self._set_results = list(set_results or [])
        self._get_value = get_value
        self._raise_on_plain_set = raise_on_plain_set
        self.set_calls: list = []
        self.get_calls: list = []

    async def set(self, key, value, nx=False, ex=None):  # noqa: ARG002
        self.set_calls.append((key, value, nx, ex))
        if self._raise_on_plain_set and not nx:
            raise RuntimeError("redis write failed")
        if self._set_results:
            return self._set_results.pop(0)
        return True

    async def get(self, key):
        self.get_calls.append(key)
        return self._get_value


def _user(user_id="u1", role="engineer", tenant_id="t1"):
    from api.dependencies import CurrentUser

    return CurrentUser(
        user_id=user_id,
        username="user",
        email="user@example.com",
        role=role,
        tenant_id=tenant_id,
    )


@pytest.fixture(autouse=True)
def _quarantine_global_state():
    """Keep cross-module process-global registries isolated per test."""
    from api import session_ownership as so

    so.reset_session_ownership()
    yield
    so.reset_session_ownership()


# ===========================================================================
# 1. api/client_ip.py
# ===========================================================================


class TestClientIp:
    def test_trusted_proxy_hops_parsing(self, monkeypatch):
        from api.client_ip import _trusted_proxy_hops

        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
        monkeypatch.delenv("TRUSTED_PROXY_COUNT", raising=False)
        assert _trusted_proxy_hops() == 0

        # Garbage first key -> ValueError -> continue; second key valid -> return
        monkeypatch.setenv("TRUSTED_PROXY_HOPS", "not-a-number")
        monkeypatch.setenv("TRUSTED_PROXY_COUNT", "3")
        assert _trusted_proxy_hops() == 3

    def test_trusted_proxy_networks_parse_and_bad_entries(self, monkeypatch):
        from api.client_ip import _trusted_proxy_networks

        monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.1, 10.0.0.0/24, , definitely-not-an-ip")
        nets = _trusted_proxy_networks()
        assert len(nets) == 2  # bad entry skipped, empty skipped

    def test_matches_trusted_proxy(self, monkeypatch):
        from api.client_ip import _matches_trusted_proxy, _trusted_proxy_networks

        monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
        nets = _trusted_proxy_networks()
        assert _matches_trusted_proxy("10.0.0.55", nets) is True
        assert _matches_trusted_proxy("not-an-ip", nets) is False  # ValueError branch
        assert _matches_trusted_proxy("192.168.1.1", nets) is False  # version/net mismatch
        assert _matches_trusted_proxy("", nets) is False

    def test_socket_peer_missing_client(self):
        from api.client_ip import socket_peer

        assert socket_peer(_FakeRequest(client_host=None)) == ""

    def test_peer_is_trusted_proxy_via_hops(self, monkeypatch):
        from api.client_ip import peer_is_trusted_proxy

        monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
        assert peer_is_trusted_proxy(_FakeRequest(client_host=None)) is True

    def test_validated_ip(self):
        from api.client_ip import _validated_ip

        assert _validated_ip("1.2.3.4") == "1.2.3.4"
        assert _validated_ip("") is None
        assert _validated_ip(None) is None
        assert _validated_ip("999.999.1.1") is None

    def test_resolve_explicit_forwarded_header(self, monkeypatch):
        from api.client_ip import resolve_client_ip

        monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
        req = _FakeRequest({"cf-connecting-ip": "203.0.113.9", "x-forwarded-for": "8.8.8.8"})
        out = resolve_client_ip(req, forwarded_headers=("cf-connecting-ip", "x-forwarded-for"))
        assert out == "203.0.113.9"

    def test_resolve_xff_rightmost_untrusted_hop(self, monkeypatch):
        from api.client_ip import resolve_client_ip

        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
        monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
        req = _FakeRequest({"x-forwarded-for": "9.9.9.9, 10.0.0.1"}, client_host="10.0.0.2")
        assert resolve_client_ip(req) == "10.0.0.1"

    def test_resolve_xff_chain_shorter_than_hops_falls_back_to_peer(self, monkeypatch):
        from api.client_ip import resolve_client_ip

        monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
        req = _FakeRequest({"x-forwarded-for": "5.5.5.5"}, client_host="10.9.9.9")
        # No explicit edge header + chain (1 hop) shorter than TRUSTED_PROXY_HOPS (2)
        # -> the header cannot identify the client: fall back to the socket peer,
        # never to parts[0] (client-controlled leftmost entry).
        assert resolve_client_ip(req, forwarded_headers=()) == "10.9.9.9"

    def test_resolve_no_forwarding_headers_returns_peer(self, monkeypatch):
        from api.client_ip import resolve_client_ip

        monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
        req = _FakeRequest({}, client_host="10.1.1.1")
        assert resolve_client_ip(req) == "10.1.1.1"

    def test_resolve_untrusted_peer_ignores_headers(self, monkeypatch):
        from api.client_ip import resolve_client_ip

        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
        monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
        req = _FakeRequest({"x-forwarded-for": "1.2.3.4"}, client_host="77.77.77.77")
        assert resolve_client_ip(req) == "77.77.77.77"


# ===========================================================================
# 2. api/security_headers.py
# ===========================================================================


async def _drive_asgi(middleware, scope):
    sent: list = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    async def downstream(_scope, _receive, _send):  # pragma: no cover
        await _send({"type": "http.response.start", "status": 200, "headers": []})
        await _send({"type": "http.response.body", "body": b"ok"})

    middleware.app = downstream
    await middleware(scope, receive, send)
    return sent


class TestSecurityHeaders:
    def test_get_allowed_hosts_parsing(self, monkeypatch):
        from api.security_headers import _get_allowed_hosts

        monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "Example.com, API.Host:8443, , trailing.")
        hosts = _get_allowed_hosts()
        assert hosts == frozenset({"example.com", "api.host:8443", "trailing"})

    def test_host_is_allowed_rules(self, monkeypatch):
        from api.security_headers import host_is_allowed

        allowed = frozenset({"example.com", "api.host:8443"})
        assert host_is_allowed("example.com", allowed) is True
        assert host_is_allowed("EXAMPLE.com", allowed) is True
        assert host_is_allowed("example.com:80", allowed) is True
        assert host_is_allowed("api.host:8443", allowed) is True
        assert host_is_allowed("[example.com]:80", allowed) is True  # IPv6-literal form
        assert host_is_allowed("evil.com", allowed) is False
        assert host_is_allowed("example.com", frozenset()) is False
        assert host_is_allowed("", allowed) is False

    def test_host_validation_enabled_env(self, monkeypatch):
        from api.security_headers import _host_validation_enabled

        monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "good.com")
        assert _host_validation_enabled() is True

    def test_host_validation_enabled_import_failure_returns_false(self, monkeypatch):
        from api.security_headers import _host_validation_enabled

        monkeypatch.delenv("ETAP_ALLOWED_HOSTS", raising=False)
        monkeypatch.setitem(sys.modules, "api.environment", None)  # import fails
        assert _host_validation_enabled() is False

    def test_validate_host_or_reject_malformed(self):
        from api.security_headers import _validate_host_or_reject

        scope = {"type": "http", "headers": [(b"host", b"not a valid host!")]}
        resp = _validate_host_or_reject(scope)
        assert resp is not None and resp.status_code == 400

    def test_validate_host_or_reject_non_allowlisted(self, monkeypatch):
        from api.security_headers import _validate_host_or_reject

        monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "good.com")
        scope = {"type": "http", "headers": [(b"host", b"evil.com")]}
        resp = _validate_host_or_reject(scope)
        assert resp is not None and resp.status_code == 400

    def test_validate_host_or_reject_allows_listed_host(self, monkeypatch):
        from api.security_headers import _validate_host_or_reject

        monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "good.com")
        scope = {"type": "http", "headers": [(b"host", b"good.com")]}
        assert _validate_host_or_reject(scope) is None

    @pytest.mark.asyncio
    async def test_https_redirect_rejects_non_allowlisted_host(self, monkeypatch):
        from api.security_headers import SecurityHeadersMiddleware

        monkeypatch.setenv("ENFORCE_HTTPS", "true")
        monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "good.com")
        mw = SecurityHeadersMiddleware(None)
        scope = {
            "type": "http",
            "scheme": "http",
            "headers": [(b"host", b"evil.com")],
            "raw_path": b"/x",
            "query_string": b"",
        }
        sent = await _drive_asgi(mw, scope)
        assert sent[0]["status"] == 400

    @pytest.mark.asyncio
    async def test_https_redirect_uses_canonical_base_url(self, monkeypatch):
        from api.security_headers import SecurityHeadersMiddleware

        monkeypatch.setenv("ENFORCE_HTTPS", "true")
        monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "good.com")
        monkeypatch.setenv("ETAP_PUBLIC_BASE_URL", "https://canonical.example/")
        mw = SecurityHeadersMiddleware(None)
        scope = {
            "type": "http",
            "scheme": "http",
            "headers": [(b"host", b"good.com")],
            "raw_path": b"/some/path",
            "query_string": b"a=1",
        }
        sent = await _drive_asgi(mw, scope)
        start = sent[0]
        assert start["status"] == 301
        location = dict(start["headers"])["Location".lower().encode()]
        assert location == b"https://canonical.example/some/path?a=1"


# ===========================================================================
# 3. api/environment.py
# ===========================================================================


class TestEnvironmentDocsPolicy:
    def test_strict_production_disables_docs(self, monkeypatch):
        from api.environment import resolve_docs_url_policy

        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.delenv("ENV", raising=False)
        monkeypatch.delenv("APP_ENV", raising=False)
        assert resolve_docs_url_policy() == (None, None, None)

    def test_staging_default_closed(self, monkeypatch):
        from api.environment import resolve_docs_url_policy

        monkeypatch.setenv("ENVIRONMENT", "staging")
        monkeypatch.delenv("ENV", raising=False)
        monkeypatch.delenv("APP_ENV", raising=False)
        monkeypatch.delenv("ENABLE_API_DOCS_STAGING", raising=False)
        monkeypatch.delenv("ENABLE_DOCS", raising=False)
        # Fail-closed staging default -> docs disabled
        assert resolve_docs_url_policy() == (None, None, None)

    def test_staging_explicit_opt_in(self, monkeypatch):
        from api.environment import resolve_docs_url_policy

        monkeypatch.setenv("ENVIRONMENT", "staging")
        monkeypatch.delenv("ENV", raising=False)
        monkeypatch.delenv("APP_ENV", raising=False)
        monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")
        assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")


# ===========================================================================
# 4. api/security_audit.py
# ===========================================================================


class TestSecurityAudit:
    def test_run_pattern_self_test_passes(self):
        from api.security_audit import run_pattern_self_test

        assert run_pattern_self_test() == []

    @pytest.mark.asyncio
    async def test_auditor_run_reports_self_test_failure_and_raw_request_finding(self, tmp_path, monkeypatch):
        """Self-test failure must log loudly; raw Request body.get() endpoint flagged."""
        import api.security_audit as sa

        # Craft a service file whose POST endpoint reads the raw Request body
        (tmp_path / "engineering_service.py").write_text(
            '@app.post("/api/v1/insecure")\n'
            "async def insecure_endpoint(request: Request):\n"
            "    body = await request.json()\n"
            '    return body.get("value")\n',
            encoding="utf-8",
        )

        monkeypatch.setattr(sa, "run_pattern_self_test", lambda: ["secret pattern failed"])
        auditor = sa.SecurityAuditor(project_root=str(tmp_path))
        report = await auditor.run()
        assert report.total_findings >= 1
        assert any("raw request body" in f.title for f in report.findings)


# ===========================================================================
# 5. engine/resilience.py
# ===========================================================================


class TestResilience:
    def test_sync_call_base_exception_releases_half_open_slot(self):
        from engine.resilience import CircuitBreaker, CircuitBreakerState

        class Boom(BaseException):
            pass

        cb = CircuitBreaker("cb-sync", failure_threshold=1, recovery_timeout=0.0, half_open_max_calls=1)
        cb._state = CircuitBreakerState.HALF_OPEN
        cb._half_open_calls = 0  # trial slot is taken during the call, released on BaseException
        with pytest.raises(Boom):
            cb.call(lambda: (_ for _ in ()).throw(Boom()))
        # slot must have been released so recovery can proceed
        assert cb._half_open_calls == 0

    @pytest.mark.asyncio
    async def test_async_call_base_exception_releases_half_open_slot(self):
        from engine.resilience import CircuitBreaker, CircuitBreakerState

        cb = CircuitBreaker("cb-async", failure_threshold=1, recovery_timeout=0.0, half_open_max_calls=1)
        cb._state = CircuitBreakerState.HALF_OPEN
        cb._half_open_calls = 0

        async def cancelled():
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await cb.async_call(cancelled)
        assert cb._half_open_calls == 0

    def test_idempotency_store_stale_key_lock_pruning(self):
        from engine.resilience import IdempotencyStore

        store = IdempotencyStore(max_entries=2)
        for i in range(7):  # > max_entries * 2
            store._key_locks[f"stale{i}"] = threading.Lock()
        out = store.get_or_record("k1", {"a": 1}, lambda: "v1")
        assert out == "v1"
        assert not any(k.startswith("stale") for k in store._key_locks)

    def test_idempotency_store_expired_prune_and_cap_eviction(self):
        from engine.resilience import IdempotencyStore

        store = IdempotencyStore(max_entries=2)
        expired = time.monotonic() - 5.0
        future = time.monotonic() + 500.0
        with store._lock:
            store._entries["exp0"] = ("h", "v", expired)  # expired entry w/ lock
            store._entries["e0"] = ("h", "v", future)
            store._entries["e1"] = ("h", "v", future - 1)
            store._entries["e2"] = ("h", "v", future - 2)  # earliest-expiring
        for k in ("exp0", "e0", "e1", "e2"):
            store._key_locks[k] = threading.Lock()

        out = store.get_or_record("k3", {"b": 2}, lambda: "v3")
        assert out == "v3"
        # expired entry + its key lock were swept (1136-1139)
        assert "exp0" not in store._entries
        assert "exp0" not in store._key_locks
        # cap enforced: earliest-expiring entry evicted before insert (1143-1154)
        assert "e2" not in store._entries
        assert "e2" not in store._key_locks
        assert "k3" in store._entries


# ===========================================================================
# 6. engine/unified_chat_core.py
# ===========================================================================


_LEXICON_JSON = {
    "study_intents": [
        {"study_type": "", "phrases": ["ignored"]},
        {
            "study_type": "load_flow",
            "phrases": ["", "run load flow analysis"],
            "requires_approval": True,
            "priority": 5,
        },
        {"study_type": "load_flow", "phrases": ["run load flow"], "priority": 9},
    ],
    "distractors": ["لا شيء"],
}


class TestUnifiedChatCore:
    @pytest.fixture(autouse=True)
    def _clear_lexicon_cache(self):
        from engine import unified_chat_core as ucc

        ucc._load_voice_intents_lexicon.cache_clear()
        yield
        ucc._load_voice_intents_lexicon.cache_clear()

    def test_lexicon_fallback_when_file_missing(self, monkeypatch):
        from engine import unified_chat_core as ucc

        monkeypatch.setattr(ucc, "_LEXICON_PATH", Path("/nonexistent/voice_intents_lexicon.json"))
        entries, distractors = ucc._load_voice_intents_lexicon()
        assert entries  # built from _STUDY_INTENT_RULES
        assert distractors == frozenset()

    def test_lexicon_custom_entries_distractors_and_ranking(self, tmp_path, monkeypatch):
        from engine import unified_chat_core as ucc

        lex = tmp_path / "voice_intents_lexicon.json"
        lex.write_text(json.dumps(_LEXICON_JSON), encoding="utf-8")
        monkeypatch.setattr(ucc, "_LEXICON_PATH", lex)

        entries, distractors = ucc._load_voice_intents_lexicon()
        # empty study_type row skipped; two load_flow entries kept
        assert [e[0] for e in entries] == ["load_flow", "load_flow"]
        assert "لا شيء" in distractors

        # empty prompt -> no intents
        assert ucc.rank_chat_study_intents("   ") == []
        # distractor utterance -> no intents
        assert ucc.rank_chat_study_intents("لا شيء") == []

        # longest-match wins; second same-type candidate loses the comparison
        ranked = ucc.rank_chat_study_intents("please run load flow analysis now")
        assert ranked, "expected at least one ranked intent"
        assert ranked[0].study_type == "load_flow"
        assert ranked[0].matched_phrase == "run load flow analysis"

    @pytest.mark.asyncio
    async def test_agent_run_store_latest_run_is_user_scoped(self, monkeypatch):
        from engine import unified_chat_core as ucc

        store = ucc.AgentRunStore()
        monkeypatch.setattr(store, "_ensure_tables", AsyncMock(return_value=None))
        rec = SimpleNamespace(to_dict=lambda: {"run_id": "r1", "user_id": "u1"})

        class _DB:
            async def execute(self, _stmt):
                return _FakeResult(scalar=rec)

        class _CM:
            async def __aenter__(self):
                return _DB()

            async def __aexit__(self, *exc):
                return False

        import api.database as api_db

        monkeypatch.setattr(api_db, "async_session", lambda: _CM())
        out = await store.get_latest_run(tenant_id="t1", user_id="u1")
        assert out == {"run_id": "r1", "user_id": "u1"}


# ===========================================================================
# 7. api/session_ownership.py
# ===========================================================================


class TestSessionOwnership:
    def test_is_auto_approve_rejects_blank_session(self):
        from api.session_ownership import is_auto_approve

        assert is_auto_approve("   ") is False

    def test_admin_set_binds_owner_and_lookup_owner_fallbacks(self):
        from api import session_ownership as so

        # first claim without tenant -> ("", sid)
        assert so.verify_ownership("sess-x", "owner1") is True

        admin = so.Actor(user_id="admin1", role="admin", is_admin=True, tenant_id="t1")
        assert so.admin_set("sess-x", admin, True, reason="ops override") is True
        # admin override bound to the discovered owner
        assert so._flags[("t1", "owner1", "sess-x")] is True
        # owner-bound read honours the flag for the real owner
        assert so.is_auto_approve("sess-x", tenant_id="", user_id="owner1") is True

        # _lookup_owner_locked fallback branches (direct, lock held)
        so._owners[("t9", "sess-loop")] = "u_t9"
        with so._lock:
            assert so._lookup_owner_locked("", "sess-loop") == "u_t9"  # loop match
            assert so._lookup_owner_locked("tX", "sess-loop") is None  # loop miss

    def test_verify_ownership_shared_invalid_principals(self):
        from api.session_ownership import OwnershipDenied, verify_ownership_shared

        with pytest.raises(OwnershipDenied):
            asyncio.run(verify_ownership_shared("  ", "u1"))
        with pytest.raises(OwnershipDenied):
            asyncio.run(verify_ownership_shared("s1", " "))

    @pytest.mark.asyncio
    async def test_verify_ownership_shared_admin_bypass(self):
        from api.session_ownership import verify_ownership_shared

        assert await verify_ownership_shared("sess-a", "admin9", is_admin=True, tenant_id="t") is True

    @pytest.mark.asyncio
    async def test_verify_ownership_shared_redis_unavailable_paths(self, monkeypatch):
        from api import session_ownership as so

        async def no_redis():
            return None

        monkeypatch.setattr("api.redis_client.get_redis", no_redis)

        # fresh session -> in-process fallback claims it
        assert await so.verify_ownership_shared("sess-f", "u1", tenant_id="t") is True
        # conflicting claim by a different user -> fallback denies (fail-closed)
        assert await so.verify_ownership_shared("sess-f", "u2", tenant_id="t") is False

    @pytest.mark.asyncio
    async def test_verify_ownership_shared_redis_claim_and_reentry(self, monkeypatch):
        from api import session_ownership as so

        client = _FakeRedis(set_results=[True])
        async def get_client():
            return client

        monkeypatch.setattr("api.redis_client.get_redis", get_client)
        assert await so.verify_ownership_shared("sess-r", "u1", tenant_id="t") is True
        assert client.set_calls and client.set_calls[0][2] is True  # nx=True
        assert so._owners[("t", "sess-r")] == "u1"  # mirrored locally

        # second replica: SET NX loses, GET returns same owner -> lease refreshed
        client2 = _FakeRedis(set_results=[False], get_value="u1")
        async def get_client2():
            return client2

        monkeypatch.setattr("api.redis_client.get_redis", get_client2)
        assert await so.verify_ownership_shared("sess-r", "u1", tenant_id="t") is True
        assert len(client2.set_calls) == 2  # NX attempt + lease refresh

    @pytest.mark.asyncio
    async def test_verify_ownership_shared_local_owner_match(self, monkeypatch):
        from api import session_ownership as so

        assert so.verify_ownership("sess-l", "u1", tenant_id="t") is True
        client = _FakeRedis(set_results=[False], get_value=None)  # redis lost the key
        async def get_client():
            return client

        monkeypatch.setattr("api.redis_client.get_redis", get_client)
        assert await so.verify_ownership_shared("sess-l", "u1", tenant_id="t") is True

    @pytest.mark.asyncio
    async def test_verify_ownership_shared_refresh_failure_still_ok(self, monkeypatch):
        from api import session_ownership as so

        client = _FakeRedis(set_results=[False], get_value="u1", raise_on_plain_set=True)
        async def get_client():
            return client

        monkeypatch.setattr("api.redis_client.get_redis", get_client)
        assert await so.verify_ownership_shared("sess-rr", "u1", tenant_id="t") is True

    @pytest.mark.asyncio
    async def test_verify_ownership_shared_conflict_denied(self, monkeypatch):
        from api import session_ownership as so

        client = _FakeRedis(set_results=[False], get_value="someone-else")
        async def get_client():
            return client

        monkeypatch.setattr("api.redis_client.get_redis", get_client)
        assert await so.verify_ownership_shared("sess-c", "u2", tenant_id="t") is False

    @pytest.mark.asyncio
    async def test_is_auto_approve_shared_paths(self, monkeypatch):
        from api import session_ownership as so

        # no user context -> fail closed
        assert await so.is_auto_approve_shared("sess-z", tenant_id="t", user_id="") is False

        # redis unavailable -> fail closed
        async def no_redis():
            return None

        monkeypatch.setattr("api.redis_client.get_redis", no_redis)
        assert await so.is_auto_approve_shared("sess-z", tenant_id="t", user_id="u1") is False

        # redis mirror says "1" -> allowed even though local store is empty
        client = _FakeRedis(get_value="1")
        async def get_client():
            return client

        monkeypatch.setattr("api.redis_client.get_redis", get_client)
        assert await so.is_auto_approve_shared("sess-z", tenant_id="t", user_id="u1") is True

    @pytest.mark.asyncio
    async def test_set_auto_approve_shared_mirrors_flag(self, monkeypatch):
        from api import session_ownership as so

        client = _FakeRedis()
        async def get_client():
            return client

        monkeypatch.setattr("api.redis_client.get_redis", get_client)
        actor = so.Actor(user_id="u1", role="engineer", is_admin=False, tenant_id="t")
        assert await so.set_auto_approve_shared("sess-m", actor, True) is True
        assert client.set_calls, "expected flag mirror write"
        key = client.set_calls[0][0]
        assert key.startswith("sessflag:t:u1:sess-m")


# ===========================================================================
# 8. api/health.py
# ===========================================================================


class TestHealth:
    @pytest.mark.asyncio
    async def test_readyz_dependency_failure_branches(self, monkeypatch):
        """DB/proj-ref/schema/flags check failures must be logged + reported generically."""
        from api import health as health_mod

        def _boom_db():
            raise RuntimeError("db connection refused")

        async def _boom_async(*_a):
            raise RuntimeError("migrations unavailable")

        def _boom_sync(*_a):
            raise RuntimeError("flag store down")

        monkeypatch.setattr(health_mod, "_check_db_health", _boom_db)
        monkeypatch.setattr(health_mod, "_get_redis_client_func", lambda: (lambda: None))
        monkeypatch.setattr("api.database.get_raw_canonical_database_url", _boom_sync)
        monkeypatch.setattr("api.database_migrations.get_head_revision", _boom_sync)
        monkeypatch.setattr("api.database_migrations.get_current_db_revision_async", _boom_async)
        monkeypatch.setattr("api.feature_flags.is_flags_initialized_from_db", _boom_sync)

        res = await health_mod.readyz()
        assert res.status_code == 503
        body = json.loads(res.body)
        checks = body["checks"]
        assert checks["db"].startswith("fail: RuntimeError")
        assert checks["redis"] == "not_configured"
        assert checks["schema_version"].startswith("unknown: RuntimeError")
        assert checks["feature_flags"].startswith("unknown: RuntimeError")

    def test_compute_ui_dist_diagnostics_against_real_ui_dist(self):
        from api.health import _compute_ui_dist_diagnostics

        diag = _compute_ui_dist_diagnostics()
        assert diag.ui_dist_present is True
        assert diag.ui_dist_entry_file and diag.ui_dist_entry_file.startswith("index-")
        assert diag.ui_dist_entry_hash and len(diag.ui_dist_entry_hash) == 16
        assert diag.computed_ui_fingerprint and diag.ui_dist_fingerprint

    @pytest.mark.asyncio
    async def test_ui_build_diagnostics_endpoint(self):
        from api.health import ui_build_diagnostics

        resp = await ui_build_diagnostics(current_user=_user(role="admin"))
        assert resp.ui_dist_present is True
        assert resp.in_sync is bool(resp.ui_dist_fingerprint == resp.computed_ui_fingerprint)

class _EvilSize:
    """Object whose __sizeof__ raises — forces the estimate guard branch."""

    def __sizeof__(self):
        raise RuntimeError("cannot size")


class TestDataImportInternals:
    def test_estimate_preview_bytes_never_raises(self):
        from api.data_import import _estimate_preview_bytes

        payload = {"buses": [_EvilSize()], "branches": [], "metadata": {"a": 1}}
        assert _estimate_preview_bytes(payload) == 0

    def test_prune_bounded_previews_per_tenant_cap(self, monkeypatch):
        from api import data_import as di

        pp = {f"t1-{i}": {"tenant_id": "t1", "created_at": i} for i in range(21)}
        pp["t2-0"] = {"tenant_id": "t2", "created_at": 99}
        monkeypatch.setattr(di, "_pending_previews", pp)
        di._prune_bounded_previews_locked("t1", 10)
        assert "t1-0" not in pp and "t1-1" not in pp  # oldest evicted
        assert "t2-0" in pp  # other tenant untouched

    def test_prune_bounded_previews_global_byte_budget(self, monkeypatch):
        from api import data_import as di

        monkeypatch.setattr(di, "_MAX_PENDING_PREVIEW_BYTES", 5)
        pp = {f"u{i}": {"tenant_id": f"t{i}", "created_at": i} for i in range(4)}
        monkeypatch.setattr(di, "_pending_previews", pp)
        di._prune_bounded_previews_locked("tx", 100)
        assert pp == {}  # everything evicted until the budget fits

    def test_truncate_preview_summary_bounds_and_flags(self):
        from api.data_import import (
            _PREVIEW_SUMMARY_MAX_RECORDS,
            _PREVIEW_SUMMARY_MAX_WARNINGS,
            _truncate_preview_summary,
        )

        summary = _truncate_preview_summary(
            {
                "buses": [{"id": i} for i in range(_PREVIEW_SUMMARY_MAX_RECORDS + 5)],
                "warnings": [f"w{i}" for i in range(_PREVIEW_SUMMARY_MAX_WARNINGS + 3)],
                "metadata": {"raw_contract": {"huge": "blob"}, "fmt": "json"},
            }
        )
        assert len(summary["buses"]) == _PREVIEW_SUMMARY_MAX_RECORDS
        assert len(summary["warnings"]) == _PREVIEW_SUMMARY_MAX_WARNINGS
        assert summary["summary_truncated"] is True
        assert "raw_contract" not in summary["metadata"]
        assert summary["metadata"]["raw_contract_omitted"] is True
        assert "summary_truncation_note" in summary

    @pytest.mark.asyncio
    async def test_load_preview_record_stale_cache_and_db_fallbacks(self, monkeypatch):
        from api import data_import as di

        stale = time.time() - di._PREVIEW_TTL_SECONDS - 10
        monkeypatch.setattr(di, "_pending_previews", {"p1": {"created_at": stale, "buses": []}})
        db = _FakeDB([_FakeResult(None)])  # DB also empty
        assert await di._load_preview_record(db, "p1") is None

        # DB row: expired lease -> None
        rec_expired = SimpleNamespace(
            expires_at=datetime.now(UTC) - timedelta(hours=1), summary_json={"buses": []}
        )
        monkeypatch.setattr(di, "_pending_previews", {})
        db2 = _FakeDB([_FakeResult(rec_expired)])
        assert await di._load_preview_record(db2, "p2") is None

        # DB row: summary not a dict -> None
        rec_bad = SimpleNamespace(
            expires_at=datetime.now(UTC) + timedelta(hours=1), summary_json="not-a-dict"
        )
        db3 = _FakeDB([_FakeResult(rec_bad)])
        assert await di._load_preview_record(db3, "p3") is None

    def test_parse_zenon_network_fail_closed_when_disabled(self, monkeypatch):
        from api import data_import as di

        monkeypatch.setattr(di, "is_strict_feature_enabled", lambda *_a, **_k: False)
        with pytest.raises(ValueError, match="disabled"):
            di._parse_zenon_network(b"{}")

    @pytest.mark.asyncio
    async def test_preview_import_rejects_oversized_parsed_model(self, monkeypatch):
        from starlette.datastructures import UploadFile

        from api import data_import as di

        monkeypatch.setattr(di, "is_feature_enabled", lambda *_a, **_k: True)
        monkeypatch.setattr(
            di,
            "_parse_model_content",
            lambda *_a, **_k: ([object()] * (di._MAX_PREVIEW_RECORDS + 1), [], {}, [], []),
        )
        upload = UploadFile(filename="case.json", file=io.BytesIO(b'{"buses": []}'))
        with pytest.raises(Exception) as ei:
            await di.preview_import(
                file=upload,
                session_id=None,
                db=AsyncMock(),
                user=_user(tenant_id="t1"),
            )
        assert getattr(ei.value, "status_code", None) == 413

    @pytest.mark.asyncio
    async def test_execute_import_rejects_truncated_preview(self, monkeypatch):
        from api import data_import as di

        monkeypatch.setattr(di, "is_feature_enabled", lambda *_a, **_k: True)
        monkeypatch.setattr(di, "_replay_idempotent", AsyncMock(return_value=None))
        monkeypatch.setattr(
            di,
            "_load_preview_record",
            AsyncMock(
                return_value={
                    "preview_id": "p1",
                    "tenant_id": "default",
                    "format": "json",
                    "summary_truncated": True,
                }
            ),
        )
        body = di.ImportExecuteRequest(preview_id="p1")
        with pytest.raises(Exception) as ei:
            await di.execute_import(
                body=body,
                db=AsyncMock(),
                user=_user(tenant_id=""),
                idempotency_key="k-trunc",
            )
        assert getattr(ei.value, "status_code", None) == 410

    @pytest.mark.asyncio
    async def test_execute_import_blocks_approval_replay(self, monkeypatch):
        from api import data_import as di

        monkeypatch.setattr(di, "is_feature_enabled", lambda *_a, **_k: True)
        monkeypatch.setattr(di, "_replay_idempotent", AsyncMock(return_value=None))
        monkeypatch.setattr(
            di,
            "_load_preview_record",
            AsyncMock(return_value={"preview_id": "p2", "tenant_id": "default", "format": "json"}),
        )
        monkeypatch.setattr(
            di,
            "_validate_import_approval",
            AsyncMock(return_value=SimpleNamespace(id="act-1", tool="data_import")),
        )
        db = AsyncMock()
        db.execute = AsyncMock(return_value=SimpleNamespace(rowcount=0))  # lost the race
        body = di.ImportExecuteRequest(preview_id="p2", approval_id="act-1")
        with pytest.raises(Exception) as ei:
            await di.execute_import(
                body=body, db=db, user=_user(tenant_id=""), idempotency_key="k-replay"
            )
        assert getattr(ei.value, "status_code", None) == 409
        db.rollback.assert_awaited()

    @pytest.mark.asyncio
    async def test_execute_import_denies_foreign_session(self, monkeypatch):
        from api import data_import as di
        from api import session_ownership as so

        monkeypatch.setattr(di, "is_feature_enabled", lambda *_a, **_k: True)
        monkeypatch.setattr(di, "_replay_idempotent", AsyncMock(return_value=None))
        monkeypatch.setattr(
            di,
            "_load_preview_record",
            AsyncMock(return_value={"preview_id": "p3", "tenant_id": "default", "format": "json"}),
        )
        monkeypatch.setattr(di, "_validate_import_approval", AsyncMock(return_value=None))
        # someone else owns the session first
        assert so.verify_ownership("sess-import", "other-user") is True
        body = di.ImportExecuteRequest(preview_id="p3", session_id="sess-import")
        with pytest.raises(Exception) as ei:
            await di.execute_import(
                body=body,
                db=AsyncMock(),
                user=_user(user_id="me", tenant_id=""),
                idempotency_key="k-sess",
            )
        assert getattr(ei.value, "status_code", None) == 403

    def test_check_action_maker_checker_tool_mismatch(self):
        from api.data_import import _check_action_maker_checker

        action = SimpleNamespace(
            id="a9", tool="study_run", requested_by_user_id="maker", decided_by_user_id="checker"
        )
        with pytest.raises(Exception) as ei:
            _check_action_maker_checker(action, "p1", "checker")
        assert "not 'data_import'" in str(getattr(ei.value, "detail", ""))


# ===========================================================================
# 10. api/study_versions.py
# ===========================================================================


def _project(status="active", tenant_id="t1"):
    return SimpleNamespace(id="p1", status=status, tenant_id=tenant_id)


def _study(tenant_id="t1"):
    return SimpleNamespace(
        id="s1", tenant_id=tenant_id, config={"buses": 3}, results={"converged": True}
    )


class TestStudyVersions:
    @pytest.mark.asyncio
    async def test_get_study_result_missing_and_deleted_project(self):
        from api.study_versions import _get_study_result

        db = _FakeDB([_FakeResult(None)])
        with pytest.raises(Exception) as ei:
            await _get_study_result("p1", "s1", db, user=_user())
        assert getattr(ei.value, "status_code", None) == 404

        from api.projects import ProjectStatus

        db2 = _FakeDB([_FakeResult(_project(status=ProjectStatus.DELETED.value))])
        with pytest.raises(Exception) as ei2:
            await _get_study_result("p1", "s1", db2, user=_user())
        assert getattr(ei2.value, "status_code", None) == 404

    @pytest.mark.asyncio
    async def test_get_study_result_success_and_tenant_mismatch(self):
        from api.study_versions import _get_study_result

        db = _FakeDB([_FakeResult(_project()), _FakeResult(_study())])
        study = await _get_study_result("p1", "s1", db, user=_user())
        assert study.id == "s1"

        db2 = _FakeDB([_FakeResult(_project()), _FakeResult(_study(tenant_id="other"))])
        with pytest.raises(Exception) as ei:
            await _get_study_result("p1", "s1", db2, user=_user())
        assert getattr(ei.value, "status_code", None) == 404

    @pytest.mark.asyncio
    async def test_create_version_happy_path(self, monkeypatch):
        import api.services.study_execution_service as exec_svc
        from api.study_versions import VersionCreateRequest, create_version

        @asynccontextmanager
        async def fake_savepoint(_db):
            yield

        monkeypatch.setattr(exec_svc, "begin_nested_savepoint", fake_savepoint, raising=False)
        monkeypatch.setattr(
            exec_svc, "get_next_revision_number", AsyncMock(return_value=3), raising=False
        )
        db = _FakeDB([_FakeResult(_project()), _FakeResult(_study())])
        resp = await create_version(
            "p1",
            "s1",
            VersionCreateRequest(label="snapshot", description="d"),
            db=db,
            user=_user(),
        )
        assert resp.version_number == 3
        assert resp.study_id == "s1"
        assert len(db.added) == 1  # the StudyVersion candidate

    @pytest.mark.asyncio
    async def test_rollback_version_creates_audit_snapshot(self, monkeypatch):
        import api.services.study_execution_service as exec_svc
        from api.study_versions import rollback_version

        @asynccontextmanager
        async def fake_savepoint(_db):
            yield

        monkeypatch.setattr(exec_svc, "begin_nested_savepoint", fake_savepoint, raising=False)
        monkeypatch.setattr(
            exec_svc, "get_next_revision_number", AsyncMock(return_value=7), raising=False
        )
        version = SimpleNamespace(
            id="v1",
            tenant_id="t1",
            version_number=2,
            config_snapshot={"buses": 1},
            results_snapshot=None,
            created_at=datetime.now(UTC),
        )
        db = _FakeDB(
            [
                _FakeResult(_project()),
                _FakeResult(_study()),
                _FakeResult(version),  # target version
                _FakeResult(version),  # re-verify
            ]
        )
        out = await rollback_version("p1", "s1", "v1", db=db, user=_user())
        assert out["version"] == 2
        assert out["audit_snapshot_version"] == 7
        assert len(db.added) == 2  # pre-rollback snapshot + study re-add


# ===========================================================================
# 11. api/agent_executor.py
# ===========================================================================


@pytest.fixture(autouse=True)
def _fresh_agent_exec_state():
    from api.agent_executor import reset_agent_exec_state

    reset_agent_exec_state()
    yield
    reset_agent_exec_state()


class TestAgentExecutor:
    async def test_verify_plan_session_ownership_exception_fails_closed(self, monkeypatch):
        from api import agent_executor as ae

        async def _boom(*_a, **_k):
            raise RuntimeError("redis down")

        monkeypatch.setattr("api.session_ownership.verify_ownership_shared", _boom)
        with pytest.raises(Exception) as ei:
            await ae._verify_plan_session_ownership("sess1", _user())
        assert getattr(ei.value, "status_code", None) == 403

    @pytest.mark.asyncio
    async def test_verify_plan_session_ownership_denied(self, monkeypatch):
        from api import agent_executor as ae

        async def _deny(*_a, **_k):
            return False

        monkeypatch.setattr("api.session_ownership.verify_ownership_shared", _deny)
        with pytest.raises(Exception) as ei:
            await ae._verify_plan_session_ownership("sess1", _user())
        assert getattr(ei.value, "status_code", None) == 403

    @pytest.mark.asyncio
    async def test_attach_plan_historical_context_failure_is_swallowed(self, monkeypatch):
        from api import agent_executor as ae

        monkeypatch.setattr("api.feature_flags.is_feature_enabled", lambda *_a, **_k: True)

        def _boom():
            raise RuntimeError("rag unavailable")

        monkeypatch.setattr(
            "api.rag_retriever_redis.get_distributed_rag_retriever", _boom, raising=False
        )
        payload: dict = {}
        await ae._attach_plan_historical_context(payload, {"q": 1}, "load_flow", "t1")
        assert "historical_context" not in payload  # best-effort, never raises

    @pytest.mark.asyncio
    async def test_submit_plan_deduplicated_return(self, monkeypatch):
        from api import agent_executor as ae

        monkeypatch.setattr(ae, "_verify_plan_session_ownership", AsyncMock(return_value=None))
        monkeypatch.setattr(ae, "_resolve_policy", lambda canonical: {})
        monkeypatch.setattr(ae, "_enforce_submit_plan_gates", AsyncMock(return_value="t1"))
        monkeypatch.setattr(
            ae, "_evaluate_and_augment_plan", AsyncMock(return_value=("auto_approved", "ok"))
        )
        monkeypatch.setattr(ae, "_emit", AsyncMock(return_value=None))

        plan = ae.ToolPlan(
            tool="load_flow", args={}, session_id="sess-d", tenant_id="t1", idempotency_key="idem-1"
        )
        user = _user()
        first = await ae.submit_plan(plan, user)
        second = await ae.submit_plan(plan, user)
        assert second["plan_id"] == first["plan_id"]
        assert second.get("deduplicated") is True

    @pytest.mark.asyncio
    async def test_find_gateway_binding_rejects_sessionless_plan(self):
        from api.agent_executor import PlanRecord, _find_gateway_binding

        plan_rec = PlanRecord(
            plan_id="p", tool="t", requested_tool="t", args={}, session_id=None, decision="pending"
        )
        out = await _find_gateway_binding(AsyncMock(), plan_rec, "t1")
        assert out == (None, "")

    async def _run_execute(self, monkeypatch, *, executor, transition_result, final_side_effect):
        from api import agent_executor as ae

        now = time.time()
        plan_rec = ae.PlanRecord(
            plan_id="plan-1",
            tool="cov_tool",
            requested_tool="cov_tool",
            args={"x": 1},
            session_id="sess-exec",
            tenant_id="t1",
            user_id="u1",
            decision="pending",
            reason="needs approval",
            created_at=now,
            expires_at=now + 300,
        )
        ae.get_state_store().save_plan(plan_rec)
        ae.register_executor("cov_tool", executor)

        monkeypatch.setattr(ae, "_emit", AsyncMock(return_value=None))
        monkeypatch.setattr(ae, "_find_gateway_binding", AsyncMock(return_value=("act-1", "hash-1")))
        monkeypatch.setattr(
            "api.approvals.transition_pending_action_to_executing",
            AsyncMock(return_value=transition_result),
        )
        monkeypatch.setattr(
            "api.approvals.transition_pending_action_final",
            AsyncMock(side_effect=final_side_effect),
        )
        return await ae.execute_plan(
            ae.ExecuteRequest(plan_id="plan-1"),
            idempotency_key="idem-x",
            db=AsyncMock(),
            user=_user(),
        )

    @pytest.mark.asyncio
    async def test_execute_plan_blocks_approval_replay_conflict(self, monkeypatch):
        async def executor(_args, _ctx):  # pragma: no cover - must not run
            raise AssertionError("executor must not run")

        with pytest.raises(Exception) as ei:
            await self._run_execute(
                monkeypatch,
                executor=executor,
                transition_result=(False, "APPROVAL_ALREADY_CONSUMED", None),
                final_side_effect=RuntimeError("unused"),
            )
        assert getattr(ei.value, "status_code", None) == 409

    @pytest.mark.asyncio
    async def test_execute_plan_failed_execution_finalization_error_swallowed(self, monkeypatch):
        async def executor(_args, _ctx):
            raise ValueError("solver exploded")

        out = await self._run_execute(
            monkeypatch,
            executor=executor,
            transition_result=(True, None, SimpleNamespace(id="act-1")),
            final_side_effect=RuntimeError("final failed"),
        )
        assert out["success"] is False
        assert out["data"]["status"] == "failed"

    @pytest.mark.asyncio
    async def test_execute_plan_success_with_finalization_error_swallowed(self, monkeypatch):
        async def executor(_args, _ctx):
            return {"result": 42}

        out = await self._run_execute(
            monkeypatch,
            executor=executor,
            transition_result=(True, None, SimpleNamespace(id="act-1")),
            final_side_effect=RuntimeError("final failed"),
        )
        assert out["success"] is True
        assert out["data"]["result"] == {"result": 42}

    @pytest.mark.asyncio
    async def test_cad_export_executor_rejects_traversal_study_run_id(self):
        from api.agent_executor import _cad_bim_export_executor

        ctx = {"tenant_id": "t1", "user_id": "u1", "role": "engineer"}
        with pytest.raises(PermissionError):
            await _cad_bim_export_executor({"study_run_id": "../evil", "study_data": {}}, ctx)

    @pytest.mark.asyncio
    async def test_cad_capability_executor_rejects_traversal_study_run_id(self):
        from api.agent_executor import _cad_bim_capability_executor

        ctx = {"tenant_id": "t1", "user_id": "u1", "role": "engineer"}
        with pytest.raises(PermissionError):
            await _cad_bim_capability_executor(
                "CAD_SLD_DXF_EXPORT", {"parameters": {"study_run_id": "../../x"}}, ctx
            )


# ===========================================================================
# 12. api/auth.py
# ===========================================================================


STRONG_PW = "Str0ngP@ss1!"


class TestAuthInfra:
    def test_provision_customer_password_validator_runs(self):
        from api.auth import ProvisionCustomerRequest

        req = ProvisionCustomerRequest(
            username="cust",
            email="cust@example.com",
            password=STRONG_PW,
            company_name="ACME",
            role="viewer",
        )
        assert req.password == STRONG_PW

    @pytest.mark.asyncio
    async def test_is_mfa_challenge_token_blacklisted_paths(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(
            "api.dependencies._decode_jwt", lambda *_a, **_k: {"sub": "u"}  # no jti
        )
        assert await auth._is_mfa_challenge_token_blacklisted("tok", AsyncMock()) is False

        monkeypatch.setattr("api.dependencies._decode_jwt", lambda *_a, **_k: {"jti": "j-1"})
        monkeypatch.setattr(auth, "_is_token_blacklisted", AsyncMock(return_value=True))
        assert await auth._is_mfa_challenge_token_blacklisted("tok", AsyncMock()) is True

    def test_record_failed_attempt_evicts_oldest_entries(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(auth, "_MAX_LOGIN_ATTEMPTS_ENTRIES", 2)
        monkeypatch.setattr(
            auth,
            "_LOGIN_ATTEMPTS",
            OrderedDict([("a", [1.0]), ("b", [2.0]), ("c", [3.0])]),
        )
        auth._record_failed_attempt("d")
        assert "a" not in auth._LOGIN_ATTEMPTS  # FIFO eviction
        assert auth._LOGIN_ATTEMPTS["d"]

    def test_step_up_credential_rate_limit_eviction_and_429(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(auth, "_STEP_UP_CREDENTIAL_MAX_ENTRIES", 3)
        monkeypatch.setattr(
            auth,
            "_step_up_attempts",
            OrderedDict([("x", [1.0]), ("y", [2.0]), ("z", [3.0]), ("w", [4.0])]),
        )
        auth._check_step_up_credential_rate_limit("victim")  # eviction branch, no raise

        monkeypatch.setattr(auth, "_STEP_UP_CREDENTIAL_MAX_ATTEMPTS", 1)
        auth._record_step_up_credential_failed_attempt("usr")
        with pytest.raises(Exception) as ei:
            auth._check_step_up_credential_rate_limit("usr")
        assert getattr(ei.value, "status_code", None) == 429

    def test_record_step_up_failed_attempt_evicts(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(auth, "_STEP_UP_CREDENTIAL_MAX_ENTRIES", 1)
        monkeypatch.setattr(auth, "_step_up_attempts", OrderedDict([("a", [1.0]), ("b", [2.0])]))
        auth._record_step_up_credential_failed_attempt("c")
        assert "a" not in auth._step_up_attempts

    @pytest.mark.asyncio
    async def test_user_service_create_integrity_error_maps_to_409(self, monkeypatch):
        from sqlalchemy.exc import IntegrityError

        import api.auth as auth

        monkeypatch.setattr(auth, "_hash_password", lambda pw: "hashed")
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_FakeResult(None))
        db.flush = AsyncMock(side_effect=IntegrityError("dup", None, Exception("users_email_key")))
        db.add = Mock()
        with pytest.raises(Exception) as ei:
            await auth.UserService.create(
                db=db, username="newu", email="newu@example.com", password=STRONG_PW
            )
        assert getattr(ei.value, "status_code", None) == 409

    @pytest.mark.asyncio
    async def test_register_public_signup_role_fails_closed(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(auth, "_validate_csrf_origin", lambda _req: None)
        monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
        monkeypatch.setenv("ETAP_PUBLIC_SIGNUP_ROLE", "supeR_admin")  # unexpected value
        monkeypatch.setenv("RESEND_WELCOME_EMAIL_ENABLED", "false")

        created_user = SimpleNamespace(
            id="u-new",
            username="pubuser",
            email="pub@example.com",
            role="viewer",
            mfa_enabled=False,
            is_active=True,
            account_status="active",
            created_at=None,
            updated_at=None,
            last_login=None,
            tenant_id="default_tenant",
        )
        monkeypatch.setattr(auth.UserService, "create", AsyncMock(return_value=created_user))
        db = AsyncMock()
        body = auth.RegisterRequest(
            username="pubuser", email="pub@example.com", password=STRONG_PW
        )
        resp = await auth.register(body, _FakeRequest({}), db)
        assert resp.role == "viewer"  # fail-closed, never the attacker-chosen role

    @pytest.mark.asyncio
    async def test_complete_mfa_challenge_login_rejects_blacklisted_token(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(auth.MfaService, "verify_challenge", staticmethod(lambda _t: "uid"))
        monkeypatch.setattr(
            auth, "_is_mfa_challenge_token_blacklisted", AsyncMock(return_value=True)
        )
        body = auth.LoginRequest(
            username="u", password=STRONG_PW, mfa_challenge_token="tok", mfa_code="123456"
        )
        with pytest.raises(Exception) as ei:
            await auth._complete_mfa_challenge_login(body, AsyncMock())
        assert getattr(ei.value, "status_code", None) == 401

    @pytest.mark.asyncio
    async def test_complete_mfa_challenge_login_blacklists_challenge_jti(self, monkeypatch):
        import api.auth as auth

        challenge = auth._create_mfa_challenge_token("uid")
        monkeypatch.setattr(auth.MfaService, "verify_challenge", staticmethod(lambda _t: "uid"))
        monkeypatch.setattr(
            auth, "_is_mfa_challenge_token_blacklisted", AsyncMock(return_value=False)
        )
        monkeypatch.setattr(
            auth.MfaService,
            "verify_and_issue_tokens",
            AsyncMock(return_value=auth.LoginResponse(access_token="a", refresh_token="r")),
        )
        blacklist = AsyncMock(return_value=True)
        monkeypatch.setattr(auth, "_blacklist_token", blacklist)

        db_user = auth.User(
            id="uid",
            username="u",
            email="u@example.com",
            password_hash="h",
            mfa_enabled=True,
            is_active=True,
            account_status="active",
        )
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_FakeResult(db_user))
        body = auth.LoginRequest(
            username="u", password=STRONG_PW, mfa_challenge_token=challenge, mfa_code="123456"
        )
        resp = await auth._complete_mfa_challenge_login(body, db)
        assert resp.access_token == "a"
        blacklist.assert_awaited_once()  # challenge jti revoked after use

    @pytest.mark.asyncio
    async def test_complete_password_login_mfa_code_path(self, monkeypatch):
        import api.auth as auth

        db_user = auth.User(
            id="uid",
            username="u",
            email="u@example.com",
            password_hash="h",
            mfa_enabled=True,
            is_active=True,
            account_status="active",
        )
        monkeypatch.setattr(
            auth.AuthService, "verify_credentials", AsyncMock(return_value=db_user)
        )
        monkeypatch.setattr(
            auth,
            "_verify_mfa_and_issue_tokens",
            AsyncMock(return_value=auth.LoginResponse(access_token="a", refresh_token="r")),
        )
        body = auth.LoginRequest(username="u", password=STRONG_PW, mfa_code="123456")
        resp = await auth._complete_password_login(body, "1.2.3.4", AsyncMock())
        assert resp.access_token == "a"

    @pytest.mark.asyncio
    async def test_login_route_dispatches_mfa_challenge_leg(self, monkeypatch):
        import api.auth as auth

        monkeypatch.setattr(auth, "_check_ip_rate_limit", AsyncMock(return_value=None))
        monkeypatch.setattr(auth, "_check_rate_limit", AsyncMock(return_value=None))
        monkeypatch.setattr(auth, "_validate_csrf_origin", lambda _req: None)
        sentinel = auth.LoginResponse(access_token="a", refresh_token="r")
        monkeypatch.setattr(
            auth, "_complete_mfa_challenge_login", AsyncMock(return_value=sentinel)
        )
        body = auth.LoginRequest(
            username="u", password=STRONG_PW, mfa_challenge_token="tok", mfa_code="123456"
        )
        out = await auth.login(_FakeRequest({}), body, AsyncMock())
        assert out is sentinel

    def test_refresh_token_precedes_revocation_overflowing_iat(self):
        from api.auth import User, _refresh_token_precedes_revocation

        user = User(username="u", email="u@example.com", password_hash="x")
        user.tokens_revoked_at = datetime.now(UTC)
        # iat too large for datetime.fromtimestamp -> fail closed
        assert _refresh_token_precedes_revocation({"iat": 1e30}, user) is True

    @pytest.mark.asyncio
    async def test_blacklist_raw_jwt_error_containment(self, monkeypatch):
        from fastapi import HTTPException

        import api.auth as auth

        monkeypatch.setattr(
            "api.dependencies._decode_jwt",
            lambda *_a, **_k: (_ for _ in ()).throw(HTTPException(status_code=401)),
        )
        with pytest.raises(HTTPException):
            await auth._blacklist_raw_jwt("tok")

        monkeypatch.setattr(
            "api.dependencies._decode_jwt",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("kaboom")),
        )
        # swallow_all_errors=False -> raise
        with pytest.raises(RuntimeError):
            await auth._blacklist_raw_jwt("tok", swallow_all_errors=False)
        # swallow_all_errors=True -> contained False
        assert await auth._blacklist_raw_jwt("tok", swallow_all_errors=True) is False

    @pytest.mark.asyncio
    async def test_revoke_logout_bearer_header_error_paths(self, monkeypatch):
        from fastapi import HTTPException

        import api.auth as auth

        assert await auth._revoke_logout_bearer_header("Basic abc") is False

        monkeypatch.setattr(
            "api.dependencies._extract_bearer_token",
            lambda _h: (_ for _ in ()).throw(HTTPException(status_code=401)),
        )
        with pytest.raises(HTTPException):
            await auth._revoke_logout_bearer_header("Bearer tok")

        monkeypatch.setattr(
            "api.dependencies._extract_bearer_token",
            lambda _h: (_ for _ in ()).throw(ValueError("bad header")),
        )
        assert await auth._revoke_logout_bearer_header("Bearer tok") is False

    @pytest.mark.asyncio
    async def test_logout_endpoint_missing_credentials_401(self):
        import api.auth as auth

        with pytest.raises(Exception) as ei:
            await auth.logout(_FakeRequest({}), user=None, body=None)
        assert getattr(ei.value, "status_code", None) == 401

    @pytest.mark.asyncio
    async def test_logout_endpoint_blacklists_body_tokens(self, monkeypatch):
        from fastapi import Response

        import api.auth as auth

        monkeypatch.setattr(auth, "_blacklist_raw_jwt", AsyncMock(return_value=True))
        body = auth.RefreshRequest(refresh_token="r1", mfa_challenge_token="c1")
        resp = await auth.logout(_FakeRequest({}), user=None, body=body)
        assert isinstance(resp, Response)
        assert resp.status_code == 204

    @pytest.mark.asyncio
    async def test_update_me_mfa_disable_requires_valid_credential(self, monkeypatch):
        import api.auth as auth

        db_user = auth.User(
            id="uid",
            username="u",
            email="u@example.com",
            password_hash="h",
            mfa_enabled=True,
            is_active=True,
            account_status="active",
        )
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_FakeResult(db_user))
        monkeypatch.setattr(auth, "_verify_password", lambda *_a: False)

        body = auth.UpdateProfileRequest(mfa_enabled=False, current_password="wrong")
        with pytest.raises(Exception) as ei:
            await auth.update_me(body, _user(), db)
        assert getattr(ei.value, "status_code", None) == 403

    @pytest.mark.asyncio
    async def test_update_me_mfa_disable_with_valid_totp(self, monkeypatch):
        import api.auth as auth

        db_user = auth.User(
            id="uid",
            username="u",
            email="u@example.com",
            password_hash="h",
            role="engineer",
            mfa_enabled=True,
            is_active=True,
            account_status="active",
        )
        db_user.totp_secret = "JBSWY3DPEHPK3PXP"
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_FakeResult(db_user))
        import security.mfa as sec_mfa

        monkeypatch.setattr(sec_mfa, "_totp_code", lambda _secret: "123456")

        body = auth.UpdateProfileRequest(mfa_enabled=False, mfa_code="123456")
        resp = await auth.update_me(body, _user(), db)
        assert resp.mfa_enabled is False
        # failed-attempt counter must have been reset after success
        import api.auth as auth_mod

        assert auth_mod._step_up_attempts.get("uid") in (None, [])

    @pytest.mark.asyncio
    async def test_change_password_wrong_current_password_is_bounded_400(self, monkeypatch):
        import api.auth as auth

        db_user = auth.User(
            id="uid",
            username="u",
            email="u@example.com",
            password_hash="h",
            is_active=True,
            account_status="active",
        )
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_FakeResult(db_user))
        monkeypatch.setattr(auth, "_verify_password", lambda *_a: False)
        body = auth.ChangePasswordRequest(current_password="wrong", new_password="NewStr0ngP@ss2!")
        with pytest.raises(Exception) as ei:
            await auth.change_password(_FakeRequest({}), body, _user(), db)
        assert getattr(ei.value, "status_code", None) == 400


# ===========================================================================
# 13. api/shared_handlers.py
# ===========================================================================


class _FakeCap:
    """Stand-in for engine.capability_registry Capability entries."""

    def __init__(self, *, agent_key="agent-x", lifecycle_status="production", feature_flag=None, capability_id="cap-x"):
        # a real entry always carries its id; the lifecycle of the arc flash study is derived from it
        self.capability_id = capability_id
        self.agent_key = agent_key
        self.lifecycle_status = lifecycle_status
        self.feature_flag = feature_flag


class _FakeRegistry:
    def __init__(self, caps):
        self._caps = caps

    def get(self, name):
        return self._caps.get(name) or self._caps.get(name.lower())


class TestSharedHandlers:
    def test_resolve_agent_catalog_status_no_capability_key(self):
        from api.shared_handlers import _resolve_agent_catalog_status

        assert _resolve_agent_catalog_status("active", None) == "active"

    def test_resolve_agent_catalog_status_import_failure(self, monkeypatch):
        from api.shared_handlers import _resolve_agent_catalog_status

        monkeypatch.setitem(sys.modules, "api.feature_flags", None)  # import fails closed
        assert _resolve_agent_catalog_status("beta", "some_cap") == "beta"

    def test_resolve_agent_catalog_status_pilot_and_beta_stages(self, monkeypatch):
        import api.feature_flags as ff
        from api.shared_handlers import _resolve_agent_catalog_status

        monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
        monkeypatch.setattr(
            ff, "DEFAULT_FEATURE_FLAGS", {"cap_pilot": {"status": "pilot"}, "cap_beta": {"status": "beta"}}
        )
        assert _resolve_agent_catalog_status("beta", "cap_pilot") == "pilot-gated"
        assert _resolve_agent_catalog_status("beta", "cap_beta") == "beta"

    def test_build_study_types_catalog_all_gate_branches(self, monkeypatch):
        import api.feature_flags as ff
        import api.shared_handlers as sh
        import engine.capability_registry as cap_reg_mod

        monkeypatch.setattr(sh, "STUDY_TYPES", ["Scada", "GhostStudy", "CableTest", "PilotStudy"])
        monkeypatch.setattr(
            cap_reg_mod,
            "get_capability_registry",
            lambda: _FakeRegistry(
                {
                    "cabletest": _FakeCap(lifecycle_status="disabled"),
                    "pilotstudy": _FakeCap(lifecycle_status="pilot", feature_flag="pilot_ff"),
                }
            ),
            raising=False,
        )
        monkeypatch.setattr(ff, "is_strict_feature_enabled", lambda *_a, **_k: False)

        out = sh.build_study_types_catalog()
        disabled = {d["study_type"]: d for d in out["disabled_studies"]}
        assert disabled["Scada"]["reason"] == "POLICY_DENIED"
        assert disabled["GhostStudy"]["reason"] == "CAPABILITY_NOT_FOUND"
        assert disabled["CableTest"]["reason"] == "CAPABILITY_DISABLED"
        assert disabled["PilotStudy"]["reason"] == "PILOT_FEATURE_FLAG_DISABLED"

    def test_build_study_types_catalog_arc_flash_lifecycle_follows_the_reference_path(self, monkeypatch):
        """The catalog, the execution policy and the orchestrator read one lifecycle function:
        the arc flash capability is DISABLED while the reference path is closed and PILOT
        (pilot flag required) while it is open."""
        import api.feature_flags as ff
        import api.shared_handlers as sh
        import engine.capability_registry as cap_reg_mod
        from fault_analysis.arc_flash_reference import ARC_FLASH_REFERENCE_FLAG as ARC_FLAG
        from tests.test_arc_flash_reference_path import FLAG_ENV as ARC_FLAG_ENV
        from tests.test_arc_flash_reference_path import RECORD_ENV as ARC_RECORD_ENV
        from tests.test_arc_flash_reference_path import _record

        monkeypatch.setattr(sh, "STUDY_TYPES", ["ArcFlash"])
        monkeypatch.setattr(
            cap_reg_mod,
            "get_capability_registry",
            lambda: _FakeRegistry(
                {"arcflash": _FakeCap(capability_id="arc_flash", lifecycle_status="disabled", feature_flag="arc_flash_pilot")}
            ),
            raising=False,
        )
        # only the reference flag is answered from the variable; the pilot flag stays closed
        monkeypatch.setattr(ff, "is_strict_feature_enabled", lambda name, **_k: name == ARC_FLAG)
        monkeypatch.delenv(ARC_FLAG_ENV, raising=False)
        monkeypatch.delenv(ARC_RECORD_ENV, raising=False)
        closed = {d["study_type"]: d for d in sh.build_study_types_catalog()["disabled_studies"]}
        assert closed["ArcFlash"]["reason"] == "CAPABILITY_DISABLED"

        monkeypatch.setenv(ARC_FLAG_ENV, "1")
        monkeypatch.setenv(ARC_RECORD_ENV, json.dumps(_record()))
        opened = {d["study_type"]: d for d in sh.build_study_types_catalog()["disabled_studies"]}
        assert opened["ArcFlash"]["status"] == "pilot"
        assert opened["ArcFlash"]["reason"] == "PILOT_FEATURE_FLAG_DISABLED"

    @staticmethod
    def _canon(status="rejected", success=False, errors=None, data=None, provenance=None):
        return SimpleNamespace(
            status=status,
            success=success,
            errors=errors or [],
            data=data,
            warnings=[],
            provenance=provenance or {},
        )

    def test_format_canonical_response_classification_branches(self):
        from api.shared_handlers import _format_canonical_study_response

        # authentication branch -> 401
        out = _format_canonical_study_response(
            "load_flow",
            self._canon(
                errors=["Authentication required"], provenance={"rejection_reason": "AUTHENTICATION_REQUIRED"}
            ),
        )
        assert out["_status"] == 401

        # authorization/policy branches -> 403
        out2 = _format_canonical_study_response(
            "load_flow",
            self._canon(errors=["denied"], provenance={"rejection_reason": "MAKER_CHECKER_VIOLATION"}),
        )
        assert out2["_status"] == 403
        assert out2["error"].startswith("MAKER_CHECKER_VIOLATION")

        out3 = _format_canonical_study_response(
            "load_flow",
            self._canon(errors=["denied"], provenance={"rejection_reason": "PILOT_FEATURE_FLAG_DISABLED"}),
        )
        assert out3["_status"] == 403
        assert out3["error"].startswith("PILOT_FEATURE_FLAG_DISABLED")

        out4 = _format_canonical_study_response(
            "load_flow",
            self._canon(errors=["denied"], provenance={"rejection_reason": "POLICY_DENIED"}),
        )
        assert out4["_status"] == 403
        assert out4["error"].startswith("POLICY_DENIED")

        # unavailable -> 503
        out5 = _format_canonical_study_response("load_flow", self._canon(status="unavailable"))
        assert out5["_status"] == 503

        # rejected (client error) -> honest 422
        out6 = _format_canonical_study_response(
            "load_flow", self._canon(status="rejected", errors=["bus_id 'X' not found in system buses"])
        )
        assert out6["_status"] == 422

        # internal failure -> honest 500 with error reference id
        out7 = _format_canonical_study_response(
            "load_flow", self._canon(status="failed", errors=["segfault in solver"])
        )
        assert out7["_status"] == 500
        assert out7["error_id"].startswith("err_")
        assert out7["error_id"] in out7["error"]

    @pytest.mark.asyncio
    async def test_run_study_lightweight_async_execution_timeout(self, monkeypatch):
        import api.shared_handlers as sh

        monkeypatch.setattr(sh, "STUDY_TYPES", ["slow_study"])
        monkeypatch.setattr(sh, "CAPABILITY_TIMEOUTS", {"slow_study": 0.05}, raising=False)
        monkeypatch.setattr(sh, "STUDY_QUEUE_TIMEOUT", 5.0, raising=False)

        def _identity(user=None, api_key=None):
            return ("u1", "t1", "engineer")

        monkeypatch.setattr(sh, "resolve_trusted_identity", _identity)

        class _Orchestrator:
            async def execute(self, _req):
                await asyncio.sleep(1.0)
                return {}

        import services.execution_orchestrator as orch_mod

        monkeypatch.setattr(orch_mod, "get_execution_orchestrator", lambda: _Orchestrator())

        out = await sh.run_study_lightweight_async("slow_study", {}, {}, user=_user())
        assert out["_status"] == 504
        assert "timed out" in out["error"]
        # slot must have been released by the done callback (runs on the loop)
        for _ in range(20):
            if sh._TENANT_ACTIVE_STUDIES.get("t1", 0) == 0:
                break
            await asyncio.sleep(0.02)
        assert sh._TENANT_ACTIVE_STUDIES.get("t1", 0) == 0

    def test_context_retrieval_denies_unscoped_tenant(self):
        from api.shared_handlers import handle_context_retrieval

        out = handle_context_retrieval("transformer sizing rules", tenant_id=None)
        assert out["count"] == 0
        assert out["chunks"] == []
        assert "not executed" in out["note"]
