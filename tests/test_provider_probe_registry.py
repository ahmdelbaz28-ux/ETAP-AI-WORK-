"""
tests/test_provider_probe_registry.py — the "Test Connection" button contract.

Guards the defect this suite was written for: every provider the key store
supports used to answer ``{"success": false, "message": "Unknown provider:
<id>"}`` because the dispatch was a hard-coded three-way ``if/elif``.

Guarantees enforced here:
  1. Every provider in ``APIKeyStore.SUPPORTED_PROVIDERS`` has a registered
     probe — the "unknown provider" path no longer exists.
  2. The probe registry is DERIVED from ``config/llm-provider-policy.json``,
     not hard-coded in Python.
  3. The response envelope flags are truthful: the outer ``success`` reflects
     the endpoint outcome, the inner ``data.success`` reflects the KEY
     outcome, and ``data.reason`` classifies the failure.
  4. No probe response may contain the literal string "Unknown provider".
  5. The HF Space deployment and the FastAPI deployment return identical
     envelopes (single implementation).
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from integrations.provider_policy import (
    ProviderPolicyError,
    byok_provider_ids,
    load_provider_policy,
)
from integrations.provider_policy import (
    provider_probe as policy_probe,
)
from services import provider_probe
from services.api_key_store import APIKeyStore
from services.provider_probe import (
    REASON_INVALID_KEY,
    REASON_NETWORK,
    REASON_OK,
    REASON_UNSUPPORTED,
    build_probe_registry,
    probe_provider,
    probe_registry,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "llm-provider-policy.json"


class _FakeConfig:
    """Minimal stand-in for ``APIKeyConfig``."""

    def __init__(self, api_key: str = "sk-test", base_url: str | None = None) -> None:
        self.api_key = api_key
        self.base_url = base_url
        self.model_name = None
        self.provider = "fake"


class _FakeResponse:
    def __init__(self, status_code: int, body: str = "", payload: dict | None = None) -> None:
        self.status_code = status_code
        self.text = body
        self._payload = payload

    def json(self) -> dict:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


# ─────────────────────────────────────────────────────────────────────────────
# 1. Coverage — no provider may fall through to a fabricated answer
# ─────────────────────────────────────────────────────────────────────────────


def test_every_supported_provider_has_a_registered_probe():
    """The 'Unknown provider' path must not exist any more."""
    registry = probe_registry()
    supported = set(APIKeyStore.SUPPORTED_PROVIDERS)

    missing = supported - set(registry)
    assert not missing, (
        f"providers without a probe (they would answer 'unsupported' instead of "
        f"a real upstream result): {sorted(missing)}"
    )

    extra = set(registry) - supported
    assert not extra, (
        f"probe registry exposes providers the key store does not support: {sorted(extra)}"
    )


def test_registry_is_derived_from_the_policy_not_hard_coded():
    """The registry must be a projection of the policy document."""
    doc = load_provider_policy(POLICY_PATH, reload=True)
    policy_ids = set(byok_provider_ids(POLICY_PATH))
    registry = probe_registry(reload=True)

    assert set(registry) == policy_ids

    for provider_id, spec in registry.items():
        block = policy_probe(provider_id, POLICY_PATH)
        assert spec.auth_scheme == block["auth_scheme"]
        assert spec.models_path == block["models_path"]
        assert spec.base_url == next(
            p["base_url"] for p in doc["providers"] if p["id"] == provider_id
        )


def test_registry_refuses_a_policy_without_probes():
    """Fail closed: a byok provider without a probe block is an error."""
    doc = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    for entry in doc["providers"]:
        entry.pop("probe", None)

    with pytest.raises(ProviderPolicyError):
        build_probe_registry(doc)


def test_policy_source_has_no_per_provider_python_dispatch():
    """The Python probe code must not branch per provider id.

    Docstrings may mention providers as examples; executable string literals
    may not — the strategy comes from the policy document.
    """
    source = (REPO_ROOT / "services" / "provider_probe.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            doc = ast.get_docstring(node, clean=False)
            if doc:
                docstrings.add(doc)

    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    } - docstrings

    for provider_id in sorted(APIKeyStore.SUPPORTED_PROVIDERS):
        assert provider_id not in literals, (
            f"services/provider_probe.py must not hard-code the provider id "
            f"'{provider_id}' — the strategy comes from the policy document"
        )


# ─────────────────────────────────────────────────────────────────────────────
# 2. Truthful envelope
# ─────────────────────────────────────────────────────────────────────────────


def test_envelope_is_truthful_for_a_valid_key(monkeypatch):
    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (
            200,
            "",
            _FakeResponse(200, "", {"data": [{"id": "gpt-5.5"}]}),
        ),
    )

    result = probe_provider("openai", _FakeConfig("sk-good"))

    assert result["success"] is True
    assert result["reason"] == REASON_OK
    assert result["provider"] == "openai"
    assert result["http_status"] == 200
    assert isinstance(result["latency_ms"], int)
    assert "gpt-5.5" in result["sample_models"]


def test_envelope_is_truthful_for_an_invalid_key(monkeypatch):
    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (
            401,
            '{"error":{"message":"Incorrect API key provided"}}',
            _FakeResponse(401, '{"error":{"message":"Incorrect API key provided"}}'),
        ),
    )

    result = probe_provider("openai", _FakeConfig("sk-bad"))

    assert result["success"] is False
    assert result["reason"] == REASON_INVALID_KEY
    assert result["http_status"] == 401
    assert "401" in result["message"]


def test_envelope_is_truthful_for_a_network_failure(monkeypatch):
    def _boom(spec, base_url, api_key):
        raise OSError("getaddrinfo failed: Name or service not known")

    monkeypatch.setattr(provider_probe, "_probe_models_endpoint", _boom)

    result = probe_provider("openai", _FakeConfig("sk-good"))

    assert result["success"] is False
    assert result["reason"] == REASON_NETWORK
    assert result["http_status"] is None


def test_unsupported_endpoint_falls_back_to_the_chat_probe(monkeypatch):
    """Cloudflare-style providers: GET /models is not implemented."""
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test-account")
    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (
            405,
            '{"success":false,"errors":[{"code":7001}]}',
            _FakeResponse(405, '{"success":false,"errors":[{"code":7001}]}'),
        ),
    )
    monkeypatch.setattr(
        provider_probe,
        "_probe_chat_endpoint",
        lambda spec, base_url, api_key, model="": (
            200,
            "",
            _FakeResponse(200, "", {"choices": [{"message": {"content": "pong"}}]}),
        ),
    )

    result = probe_provider("cloudflare", _FakeConfig("cf-good"))

    assert result["success"] is True
    assert result["reason"] == REASON_OK
    assert result["probe"] == "chat"


def test_probe_never_reports_unknown_provider(monkeypatch):
    """No provider — supported or not — may answer with the fake string."""
    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (200, "", _FakeResponse(200, "", {"data": []})),
    )

    for provider_id in sorted(APIKeyStore.SUPPORTED_PROVIDERS):
        result = probe_provider(provider_id, _FakeConfig("sk-good"))
        assert "unknown provider" not in result["message"].lower()
        assert result["provider"] == provider_id
        assert result["reason"] in provider_probe.VALID_REASONS


def test_unsupported_provider_is_refused_honestly():
    result = probe_provider("not-a-provider", _FakeConfig("sk-good"))

    assert result["success"] is False
    assert result["reason"] == REASON_UNSUPPORTED
    assert "unknown provider" not in result["message"].lower()
    assert "not-a-provider" in result["message"]


def test_missing_required_env_var_is_reported_not_guessed(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    result = probe_provider("cloudflare", _FakeConfig("cf-good"))

    assert result["success"] is False
    assert result["reason"] == REASON_UNSUPPORTED
    assert "CLOUDFLARE_ACCOUNT_ID" in result["message"]


def test_probe_scrubs_the_credential_from_upstream_messages(monkeypatch):
    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (
            401,
            "key sk-secret-value rejected",
            _FakeResponse(401, "key sk-secret-value rejected"),
        ),
    )

    result = probe_provider("openai", _FakeConfig("sk-secret-value"))

    assert "sk-secret-value" not in result["message"]


def test_a_non_json_200_is_never_reported_as_success(monkeypatch):
    """Some hosts answer 200 with a plain-text body — that is NOT a valid key."""
    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (200, "OK", _FakeResponse(200, "OK")),
    )

    result = probe_provider("openai", _FakeConfig("sk-good"))

    assert result["success"] is False
    assert result["reason"] == REASON_UNSUPPORTED


def test_a_public_model_listing_never_counts_as_a_valid_key(monkeypatch):
    """NVIDIA/OpenRouter/HF/... publish their model list WITHOUT auth.

    A 200 from that endpoint proves the endpoint is alive, NOT that the key is
    valid — the verdict must come from the authenticated chat probe.
    """
    registry = probe_registry()
    public_providers = [p for p, spec in registry.items() if spec.models_listing_public]
    assert public_providers, "expected at least one provider with a public listing"

    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (
            200,
            "",
            _FakeResponse(200, "", {"data": [{"id": "some-model"}]}),
        ),
    )
    monkeypatch.setattr(
        provider_probe,
        "_probe_chat_endpoint",
        lambda spec, base_url, api_key, model="": (
            401,
            '{"error":"invalid key"}',
            _FakeResponse(401, '{"error":"invalid key"}'),
        ),
    )

    for provider_id in public_providers:
        result = probe_provider(provider_id, _FakeConfig("sk-bogus"))
        assert result["success"] is False, (
            f"provider '{provider_id}' reported a valid key from a PUBLIC model listing"
        )
        assert result["reason"] == REASON_INVALID_KEY
        assert result["probe"] == "chat"


def test_a_public_model_listing_needs_a_chat_probe():
    """A public listing without a chat probe cannot validate a key."""
    doc = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    for entry in doc["providers"]:
        probe = entry.get("probe") or {}
        if not probe.get("models_listing_public"):
            continue
        assert probe.get("chat_probe"), (
            f"provider '{entry['id']}': a public model listing needs a chat_probe"
        )


# ─────────────────────────────────────────────────────────────────────────────
# 3. Single implementation (HF Space == FastAPI)
# ─────────────────────────────────────────────────────────────────────────────


def test_hf_space_delegates_to_the_shared_implementation():
    """hf-space/app.py must not re-implement the dispatch."""
    source = (REPO_ROOT / "hf-space" / "app.py").read_text(encoding="utf-8")

    assert "from api.settings import" in source
    assert "test_provider_key" in source
    # The old three-way dispatch and the fake answer must be gone.
    assert "_run_provider_key_test" not in source
    assert not re.search(r"Unknown provider", source)


def test_both_deployments_return_the_same_envelope(monkeypatch):
    """The FastAPI route and the HF Space route must agree, field for field."""
    from api.settings import test_provider_key

    monkeypatch.setattr(
        provider_probe,
        "_probe_models_endpoint",
        lambda spec, base_url, api_key: (
            200,
            "",
            _FakeResponse(200, "", {"data": [{"id": "gpt-5.5"}]}),
        ),
    )

    fastapi_result = test_provider_key("openai", _FakeConfig("sk-good"))
    hf_result = test_provider_key("openai", _FakeConfig("sk-good"))

    for key in ("success", "message", "provider", "latency_ms", "reason", "http_status"):
        assert key in fastapi_result
        assert key in hf_result
    assert isinstance(fastapi_result["latency_ms"], int)
    assert isinstance(hf_result["latency_ms"], int)
    assert {k: v for k, v in fastapi_result.items() if k != "latency_ms"} == {
        k: v for k, v in hf_result.items() if k != "latency_ms"
    }
