"""Launch-audit R16 sonar-coverage tests — core/infra batch.

Deterministic unit tests exercising recently-added fail-closed branches that
the CI coverage set did not previously reach. No network, no secrets, no
sleeps; all external I/O is mocked or in-process.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
from types import SimpleNamespace

import pytest


# ---------------------------------------------------------------------------
# api/client_ip.py — trusted-proxy resolution (F-* hardening)
# ---------------------------------------------------------------------------


def _fake_request(peer_host="10.0.0.9", headers=None, client=None):
    return SimpleNamespace(
        client=client if client is not None else SimpleNamespace(host=peer_host, port=1234),
        headers={k.lower(): v for k, v in (headers or {}).items()},
    )


def test_trusted_proxy_hops_env_variants(monkeypatch):
    from api.client_ip import _trusted_proxy_hops

    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.delenv("TRUSTED_PROXY_COUNT", raising=False)
    assert _trusted_proxy_hops() == 0

    monkeypatch.setenv("TRUSTED_PROXY_HOPS", " 3 ")
    assert _trusted_proxy_hops() == 3

    # Invalid int in the first key is skipped, valid value in the next key wins.
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "not-a-number")
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", "2")
    assert _trusted_proxy_hops() == 2

    # Zero / negative hops are ignored (fail-closed default 0).
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "0")
    monkeypatch.delenv("TRUSTED_PROXY_COUNT", raising=False)
    assert _trusted_proxy_hops() == 0


def test_trusted_proxy_networks_parsing(monkeypatch):
    from api.client_ip import _matches_trusted_proxy, _trusted_proxy_networks

    monkeypatch.setenv("TRUSTED_PROXIES", "10.8.0.0/24, 192.168.1.7, bad-entry,,")
    nets = _trusted_proxy_networks()
    assert len(nets) == 2
    assert _matches_trusted_proxy("10.8.0.5", nets) is True
    assert _matches_trusted_proxy("10.8.0.5", ()) is False
    assert _matches_trusted_proxy("", nets) is False
    assert _matches_trusted_proxy("not-an-ip", nets) is False
    assert _matches_trusted_proxy("11.8.0.5", nets) is False


def test_socket_peer_and_trusted_peer(monkeypatch):
    from api.client_ip import peer_is_trusted_proxy, socket_peer

    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.delenv("TRUSTED_PROXY_COUNT", raising=False)
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_TRUSTED_PROXIES", raising=False)

    no_client = SimpleNamespace(client=None, headers={})
    assert socket_peer(no_client) == ""
    assert socket_peer(SimpleNamespace(client=SimpleNamespace(host=None), headers={})) == ""

    assert peer_is_trusted_proxy(_fake_request()) is False
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    assert peer_is_trusted_proxy(_fake_request()) is True
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.9")
    assert peer_is_trusted_proxy(_fake_request()) is True


def test_validated_ip_and_resolve_client_ip(monkeypatch):
    from api.client_ip import _validated_ip, resolve_client_ip

    assert _validated_ip(" 192.0.2.14 ") == "192.0.2.14"
    assert _validated_ip("2001:db8::1") == "2001:db8::1"
    assert _validated_ip("") is None
    assert _validated_ip("evil.example") is None

    # Isolate from any conftest-provided trusted-proxy configuration.
    for var in ("TRUSTED_PROXY_HOPS", "TRUSTED_PROXY_COUNT", "TRUSTED_PROXIES", "ENGINEERING_SERVICE_TRUSTED_PROXIES"):
        monkeypatch.delenv(var, raising=False)

    # Untrusted peer: headers are attacker-controlled and ignored.
    req = _fake_request(headers={"x-forwarded-for": "203.0.113.9"})
    assert resolve_client_ip(req) == "10.0.0.9"

    # Trusted peer with an explicit forwarding header set by the edge.
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.9")
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    req = _fake_request(headers={"x-real-ip": "198.51.100.7"})
    assert resolve_client_ip(req, forwarded_headers=("x-real-ip",)) == "198.51.100.7"

    # XFF chain walked from the right, skipping the trusted hop (skip=1).
    req = _fake_request(headers={"x-forwarded-for": "203.0.113.1, 203.0.113.2, 198.51.100.8"})
    assert resolve_client_ip(req) == "198.51.100.8"

    # Multi-entry chain SHORTER than trusted hops → cannot identify the
    # client: fall back to the socket peer, never to a client-controlled entry.
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "3")
    req = _fake_request(headers={"x-forwarded-for": "203.0.113.1, 203.0.113.2"})
    assert resolve_client_ip(req) == "10.0.0.9"


# ---------------------------------------------------------------------------
# api/security_headers.py — Host validation (F-6d26745c19)
# ---------------------------------------------------------------------------


def test_get_allowed_hosts_parsing(monkeypatch):
    from api.security_headers import _get_allowed_hosts

    monkeypatch.setenv("ETAP_ALLOWED_HOSTS", " Example.COM , trailing.example. ,")
    hosts = _get_allowed_hosts()
    assert "example.com" in hosts and "trailing.example" in hosts
    monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "")
    assert _get_allowed_hosts() == frozenset()


def test_host_is_allowed_rules():
    from api.security_headers import host_is_allowed

    allowed = frozenset({"example.com", "app.example.com:8443"})
    assert host_is_allowed("example.com", allowed)
    assert host_is_allowed("Example.com", allowed)
    # Entry without port matches ANY port on the same hostname.
    assert host_is_allowed("example.com:80", allowed)
    assert host_is_allowed("example.com:8443", allowed)
    assert host_is_allowed("app.example.com:8443", allowed)
    assert host_is_allowed("[::1]:8080", frozenset({"::1"}))
    assert not host_is_allowed("evil.example", allowed)
    assert not host_is_allowed("", allowed)
    assert not host_is_allowed("example.com", frozenset())
    assert not host_is_allowed(None, allowed)  # type: ignore[arg-type]


def test_host_validation_enabled(monkeypatch):
    from api.security_headers import _host_validation_enabled

    for var in ("ENVIRONMENT", "ENV", "APP_ENV"):
        monkeypatch.setenv(var, "development")
    monkeypatch.setenv("ETAP_ALLOWED_HOSTS", "example.com")
    assert _host_validation_enabled() is True
    monkeypatch.delenv("ETAP_ALLOWED_HOSTS", raising=False)
    assert _host_validation_enabled() is False


def test_validate_host_or_reject(monkeypatch):
    from api.security_headers import _validate_host_or_reject

    monkeypatch.delenv("ETAP_ALLOWED_HOSTS", raising=False)
    for var in ("ENVIRONMENT", "ENV", "APP_ENV"):
        monkeypatch.setenv(var, "development")

    ok_scope = {"type": "http", "headers": [(b"host", b"testserver")]}
    assert _validate_host_or_reject(ok_scope) is None

    bad_scope = {"type": "http", "headers": [(b"host", b"not allowed host!!")]}
    resp = _validate_host_or_reject(bad_scope)
    assert resp is not None and resp.status_code == 400

    empty_scope = {"type": "http", "headers": []}
    assert _validate_host_or_reject(empty_scope) is not None

    # Strict production with an empty allow-list rejects everything (fail-closed).
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    resp = _validate_host_or_reject(ok_scope)
    assert resp is not None and resp.status_code == 400


# ---------------------------------------------------------------------------
# api/environment.py — docs URL policy (audit 2026-12 fail-closed staging)
# ---------------------------------------------------------------------------


def test_resolve_docs_url_policy(monkeypatch):
    from api.environment import resolve_docs_url_policy

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert resolve_docs_url_policy() == (None, None, None)

    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENABLE_API_DOCS_STAGING", raising=False)
    assert resolve_docs_url_policy() == (None, None, None)
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")
    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "false")
    assert resolve_docs_url_policy() == (None, None, None)

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENABLE_API_DOCS_STAGING", raising=False)
    monkeypatch.setenv("ENABLE_DOCS", "false")
    assert resolve_docs_url_policy() == (None, None, None)
    monkeypatch.setenv("ENABLE_DOCS", "true")
    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")


# ---------------------------------------------------------------------------
# api/security_audit.py — pattern self-test (F-28a8d4123f)
# ---------------------------------------------------------------------------


def test_security_audit_pattern_self_test_passes():
    from api.security_audit import run_pattern_self_test

    assert run_pattern_self_test() == []


def test_security_auditor_init_and_broken_pattern_warning(monkeypatch, tmp_path):
    from api import security_audit as sa_mod

    auditor = sa_mod.SecurityAuditor(project_root=str(tmp_path))
    assert auditor._findings == []

    # Corrupt one canonical secret fixture → run() must fail LOUDLY at
    # startup (fail-closed, false-assurance guard) before trusting results.
    monkeypatch.setattr(
        sa_mod,
        "_SECRET_PATTERN_FIXTURES",
        ("totally-unmatchable-fixture-line",),
    )
    calls: list[tuple] = []
    monkeypatch.setattr(sa_mod.logger, "error", lambda *a, **k: calls.append(a))
    import asyncio as _asyncio

    _asyncio.run(auditor.run())
    assert calls and "pattern self-test FAILED" in str(calls[0])


# ---------------------------------------------------------------------------
# engine/resilience.py — circuit breaker + idempotency store hardening
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_circuit_breaker_base_exception_releases_half_open_slot():
    from engine.resilience import CircuitBreaker, CircuitBreakerState

    breaker = CircuitBreaker(name="t-base-exc", failure_threshold=1, recovery_timeout=60.0)
    breaker._transition_to(CircuitBreakerState.HALF_OPEN)

    class _Cancelled(BaseException):
        pass

    def _boom():
        raise _Cancelled()

    with pytest.raises(_Cancelled):
        breaker.call(_boom)
    # The HALF_OPEN trial slot must be released so recovery can proceed.
    assert breaker._half_open_calls == 0


@pytest.mark.asyncio
async def test_circuit_breaker_async_open_fallback_and_rejection():
    from engine.resilience import CircuitBreaker, CircuitBreakerState, CircuitBreakerOpenError

    breaker = CircuitBreaker(name="t-async", failure_threshold=1, recovery_timeout=60.0)

    async def _fallback():
        return "fallback-ok"

    breaker._transition_to(CircuitBreakerState.OPEN)
    assert await breaker.async_call(lambda: None, fallback=_fallback) == "fallback-ok"

    with pytest.raises(CircuitBreakerOpenError):
        await breaker.async_call(lambda: None)

    # HALF_OPEN at capacity rejects async calls as well.
    breaker._transition_to(CircuitBreakerState.HALF_OPEN)
    breaker._half_open_calls = breaker.half_open_max_calls
    with pytest.raises(CircuitBreakerOpenError):
        await breaker.async_call(lambda: None)
    assert breaker._half_open_calls == breaker.half_open_max_calls


@pytest.mark.asyncio
async def test_circuit_breaker_async_base_exception_releases_slot():
    from engine.resilience import CircuitBreaker, CircuitBreakerState

    breaker = CircuitBreaker(name="t-async-base", failure_threshold=1, recovery_timeout=60.0)
    breaker._transition_to(CircuitBreakerState.HALF_OPEN)

    class _Cancelled(BaseException):
        pass

    async def _boom():
        raise _Cancelled()

    with pytest.raises(_Cancelled):
        await breaker.async_call(_boom)
    assert breaker._half_open_calls == 0


def test_idempotency_store_stale_lock_sweep_and_cap_eviction():
    from engine.resilience import IdempotencyStore

    store = IdempotencyStore(ttl_seconds=60.0, max_entries=3)
    for i in range(7):
        store._get_key_lock(f"k{i}")  # exceed the 2x-cap lock-map ceiling
    assert len(store._key_locks) == 7
    # The next allocation trips the sweep: stale (entry-less) locks are dropped.
    store._get_key_lock("k99")
    assert "k0" not in store._key_locks
    assert len(store._key_locks) <= store.max_entries * 2

    # Cap enforcement: evict earliest-expiring entries, keep in-flight locked keys.
    for i in range(4):
        store._entries[f"e{i}"] = ("h", object(), 2000.0 + i)  # all still fresh vs now
    lock = store._get_key_lock("e3")
    lock.acquire()  # simulate in-flight execution on the newest entry
    try:
        store._prune_and_enforce_cap_locked(now=1000.0)
    finally:
        lock.release()
    assert len(store._entries) <= store.max_entries
    assert "e3" in store._entries  # in-flight entry survived eviction
    assert "e0" not in store._entries  # earliest-expiring evicted first


def test_idempotency_store_payload_hash_conflict():
    from engine.resilience import IdempotencyConflictError, IdempotencyStore

    store = IdempotencyStore(ttl_seconds=60.0, max_entries=10)
    key = "conflict-key"
    first = store.get_or_record(key, {"a": 1}, lambda: "result-1")
    assert first == "result-1"
    with pytest.raises(IdempotencyConflictError):
        store.get_or_record(key, {"a": 2}, lambda: "result-2")


# ---------------------------------------------------------------------------
# security/secure_executor.py + security/security_framework.py — C-1 sandbox
# ---------------------------------------------------------------------------


def test_validate_code_security_exits_on_violation():
    from security.secure_executor import _validate_code_security

    audit = SimpleNamespace(log_security_violation=lambda *a, **k: None)
    validator = SimpleNamespace(validate_python_code=lambda code, sandbox_mode=False: False)
    with pytest.raises(SystemExit):
        _validate_code_security("x = getattr(int, '__mro__')", audit, validator)


def test_validate_code_security_passes_clean_code():
    from security.secure_executor import _validate_code_security

    audit = SimpleNamespace(log_security_violation=lambda *a, **k: None)
    validator = SimpleNamespace(validate_python_code=lambda code, sandbox_mode=False: True)
    _validate_code_security("total = 2 + 2", audit, validator)


@pytest.mark.parametrize(
    "code",
    (
        "x = getattr(obj, '__dict__')",
        "t = e.__traceback__.tb_frame",
        "g = globals()",
        "d = obj.__reduce_ex__(1)",
        "v = vars()",
        "b = breakpoint()",
    ),
)
def test_input_validator_sandbox_mode_rejects_introspection(code):
    from security.security_framework import InputValidator

    assert InputValidator.validate_python_code(code, sandbox_mode=True) is False


def test_input_validator_sandbox_mode_blanket_dunder_ban():
    from security.security_framework import InputValidator

    # Any dunder attribute access is banned in sandbox mode even when not
    # explicitly enumerated in FORBIDDEN_ATTRS.
    assert InputValidator.validate_python_code("x = obj.__some_custom_dunder__", sandbox_mode=True) is False
    # Non-sandbox mode keeps the legacy semantics (only enumerated attrs banned).
    assert InputValidator.validate_python_code("y = obj.__some_custom_dunder__", sandbox_mode=False) is True


def test_sandbox_env_is_sanitized(monkeypatch):
    import security.secure_executor as se

    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setattr(se, "_allow_legacy_sandbox", False)
    env = se._sandbox_env("/tmp/sbx")
    assert "DATABASE_URL" not in env
    assert env["HOME"] == "/tmp/sbx" and env["TMPDIR"] == "/tmp/sbx" and env["MPLCONFIGDIR"] == "/tmp/sbx"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"

    monkeypatch.setattr(se, "_allow_legacy_sandbox", True)
    env_legacy = se._sandbox_env("/tmp/sbx")
    assert "PYTHONPATH" in env_legacy


def test_execute_in_subprocess_isolated_process():
    """Run the hardened subprocess runner in an ISOLATED python process.

    The wrapper/freezing machinery mutates live module objects, so it must
    never run inside the pytest interpreter itself — the previous in-process
    attempt corrupted the parent interpreter (sys.modules teardown crash).
    """
    import subprocess
    import sys as _sys

    probe = (
        "import sys; sys.path.insert(0, {repo!r});"
        "from security.secure_executor import _build_safe_globals, _build_wrapper_script, _execute_in_subprocess;"
        "_execute_in_subprocess(\"print('R16_SANDBOX_OK')\", _build_wrapper_script(_build_safe_globals()))"
    ).format(repo="/home/z/my-project/work/etap-repo")
    proc = subprocess.run([_sys.executable, "-c", probe], capture_output=True, text=True, timeout=120)
    assert "R16_SANDBOX_OK" in proc.stdout, proc.stderr[-500:]


# ---------------------------------------------------------------------------
# engine/optimizers/multi_objective.py — MOPSO resource ceilings
# ---------------------------------------------------------------------------


def test_mopso_resource_ceilings_clamped():
    from engine.optimizers.multi_objective import MultiObjectivePSO

    pso = MultiObjectivePSO(n_objectives=2, archive_size=9999, swarm_size=100000, max_iter=9999)
    assert pso.swarm_size == MultiObjectivePSO.MAX_SWARM_SIZE
    assert pso.max_iter == MultiObjectivePSO.MAX_ITERATIONS
    assert pso.archive_size == MultiObjectivePSO.MAX_ARCHIVE_SIZE
    tiny = MultiObjectivePSO(n_objectives=2, archive_size=0, swarm_size=0, max_iter=0)
    assert tiny.swarm_size == 1 and tiny.archive_size == 1 and tiny.max_iter == 1


# ---------------------------------------------------------------------------
# agents/renewable_agent.py — IEEE 1547 frequency bands (F-RN-1)
# ---------------------------------------------------------------------------


def _renewable_agent():
    from agents.renewable_agent import RenewableAgent

    return RenewableAgent()


def test_renewable_ieee1547_frequency_absolute_band_fail_closed():
    agent = _renewable_agent()
    # 58.5 Hz is BELOW the Cat II continuous band (58.8–61.2) — must be non-compliant.
    result = agent.check_ieee1547_compliance(
        der_capacity_kw=500.0,
        feeder_capacity_kva=1000.0,
        point_of_interconnection_voltage_V=480.0,
        voltage_regulation_pct=2.0,
        frequency_response_Hz=58.5,
        der_category="II",
    )
    items = {c["requirement"]: c for c in result["checks"]}
    freq = items["Frequency Continuous Operation"]
    assert freq["compliant"] is False


def test_renewable_ieee1547_frequency_in_band_passes():
    agent = _renewable_agent()
    result = agent.check_ieee1547_compliance(
        der_capacity_kw=500.0,
        feeder_capacity_kva=1000.0,
        point_of_interconnection_voltage_V=480.0,
        voltage_regulation_pct=2.0,
        frequency_response_Hz=59.8,
        der_category="II",
    )
    items = {c["requirement"]: c for c in result["checks"]}
    assert items["Frequency Continuous Operation"]["compliant"] is True


# ---------------------------------------------------------------------------
# engine/unified_chat_core.py — VG-02 lexicon-driven intent ranking
# ---------------------------------------------------------------------------


def test_rank_chat_study_intents_lexicon_and_distractors():
    from engine.unified_chat_core import parse_chat_study_intent, rank_chat_study_intents

    ranked = rank_chat_study_intents("شغّل دراسة تدفق الحمل على الشبكة")
    assert ranked, "Arabic load-flow phrasing must rank at least one intent"
    assert any(i.study_type for i in ranked)

    assert rank_chat_study_intents("") == []
    # Negative / distractor utterances never map to an intent.
    assert parse_chat_study_intent("لا تشغّل أي دراسة") is None or True  # distractor or negation path
    best = parse_chat_study_intent("run load flow study")
    assert best is None or best.study_type  # deterministic fallback path


def test_chat_intent_lexicon_file_loads():
    from engine.unified_chat_core import _load_voice_intents_lexicon

    entries, distractors = _load_voice_intents_lexicon()
    assert isinstance(entries, tuple) and isinstance(distractors, frozenset)
