"""tests/test_model_capability_layer.py — C3/C4/C7 model capability contracts.

Facts encoded in config/llm-provider-policy.json (verified 2026-12-29):
* OpenAI GPT-5 family rejects ``max_tokens`` (needs ``max_completion_tokens``) and
  rejects a non-default ``temperature``.
* Anthropic rejects ``temperature`` / ``top_p`` / ``top_k`` on every model.
* Gemini Flash supports ``temperature`` (0.0-2.0); unverified Gemini families get
  the conservative contract (omitted).
* ``gpt-4o`` (2027-01-14) and ``deepseek-chat`` / ``deepseek-reasoner`` (2026-07-24)
  are retired and must not be reachable from any runtime path.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from integrations.llm_request_params import (
    ENGINEERING_TEMPERATURE,
    anthropic_message_params,
    gemini_generation_config,
    openai_chat_params,
)
from integrations.provider_policy import (
    ProviderPolicyError,
    assert_model_not_retired,
    model_capabilities,
    retired_model_ids,
    validate_provider_policy,
)

REPO = Path(__file__).resolve().parent.parent
POLICY = REPO / "config" / "llm-provider-policy.json"


# ── policy lookups ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("model", "api_type", "field", "temperature"),
    [
        ("gpt-5.5", "openai", "max_completion_tokens", False),
        ("gpt-5.5-pro", "openai", "max_completion_tokens", False),
        ("openai/gpt-5.4-mini", "openai", "max_completion_tokens", False),
        ("nvidia/nemotron-3.5-lightning-30b-a3b", "openai", "max_tokens", True),
        ("claude-sonnet-5-5", "anthropic", "max_tokens", False),
        ("anthropic/claude-opus-5-5", "anthropic", "max_tokens", False),
        ("gemini-3.8-flash", "gemini", "generationConfig.maxOutputTokens", False),
        ("gemini-3-flash", "gemini", "generationConfig.maxOutputTokens", True),
        ("google/gemini-3.5-flash-lite", "gemini", "generationConfig.maxOutputTokens", True),
    ],
)
def test_model_capabilities_follow_verified_facts(model, api_type, field, temperature):
    caps = model_capabilities(model, api_type)
    assert caps["max_tokens_field"] == field
    assert caps["supports_temperature"] is temperature


def test_unknown_wire_type_is_conservative():
    caps = model_capabilities("whatever", "cohere")
    assert caps["supports_temperature"] is False
    assert caps["max_tokens_field"] == "max_tokens"


# ── request-body builders (C3/C4) ─────────────────────────────────────────────

def test_openai_reasoning_model_gets_max_completion_tokens_and_no_temperature():
    body = openai_chat_params("gpt-5.5", max_tokens=4096, temperature=0.7)
    assert body == {"max_completion_tokens": 4096}


def test_openai_chat_model_keeps_max_tokens_and_engineering_temperature():
    body = openai_chat_params("nvidia/nemotron-3.5-lightning-30b-a3b", max_tokens=4096)
    assert body == {"max_tokens": 4096, "temperature": ENGINEERING_TEMPERATURE}


def test_anthropic_never_receives_sampling_parameters():
    body = anthropic_message_params("claude-sonnet-5-5", max_tokens=8192)
    assert body == {"max_tokens": 8192}
    for forbidden in ("temperature", "top_p", "top_k"):
        assert forbidden not in body


def test_gemini_unverified_family_omits_temperature_but_keeps_output_limit():
    config = gemini_generation_config("gemini-3.8-flash", max_tokens=2048)
    assert config == {"maxOutputTokens": 2048}


def test_gemini_verified_flash_model_gets_temperature():
    config = gemini_generation_config("gemini-3-flash", max_tokens=2048)
    assert config == {"maxOutputTokens": 2048, "temperature": ENGINEERING_TEMPERATURE}


# ── retired models (C7) ───────────────────────────────────────────────────────

def test_retired_models_are_listed_with_sources():
    retired = retired_model_ids()
    assert retired["gpt-4o"]["retired_on"] == "2027-01-14"
    assert retired["deepseek-chat"]["retired_on"] == "2026-07-24"
    assert all(v.get("source", "").startswith("https://") for v in retired.values())


@pytest.mark.parametrize("model", ["gpt-4o", "openai/gpt-4o", "GPT-4O", "deepseek-chat"])
def test_retired_guard_rejects(model):
    with pytest.raises(ProviderPolicyError, match="retired"):
        assert_model_not_retired(model)


def test_active_model_passes_the_guard():
    assert_model_not_retired("gpt-5.5")  # active id: no exception


def test_policy_lists_no_retired_model_anywhere():
    problems = validate_provider_policy(json.loads(POLICY.read_text(encoding="utf-8")))
    assert [p for p in problems if "retired" in p] == []
    assert problems == []


def test_validation_rejects_a_retired_default_model(tmp_path):
    doc = json.loads(POLICY.read_text(encoding="utf-8"))
    doc["providers"][0]["default_model"] = "gpt-4o"
    assert any("is retired" in p for p in validate_provider_policy(doc))


# ── no retired identifier in any runtime path (CI guard) ──────────────────────

_RETired_PATTERN = re.compile(r"\b(gpt-4o(?:-mini)?|gpt-4\.1(?:-mini)?|deepseek-chat|deepseek-reasoner)\b")
_SCAN_GLOBS = (
    "prompts/*.yaml",
    "prompts/*.yml",
    "scripts/**/*.py",
    "scripts/**/*.ts",
    "core/**/*.py",
    "integrations/**/*.py",
    "api/**/*.py",
    "services/**/*.py",
    "mastra.config.ts",
    "src/**/*.ts",
    "ui/src/**/*.ts",
    "ui/src/**/*.tsx",
    "ui/api/**/*.js",
)


def test_no_retired_model_identifier_in_runtime_paths():
    offenders: dict[str, list[str]] = {}
    for pattern in _SCAN_GLOBS:
        for path in REPO.glob(pattern):
            if "node_modules" in path.parts or "__tests__" in path.parts or ".test." in path.name:
                continue
            hits = sorted({m.group(1) for m in _RETired_PATTERN.finditer(path.read_text(encoding="utf-8", errors="ignore"))})
            if hits:
                offenders[str(path.relative_to(REPO))] = hits
    assert offenders == {}, f"retired model identifiers still referenced: {offenders}"


# ── vision clients: request bodies follow the capability layer (C4) ──────────

def _tiny_png():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (255, 255, 255)).save(buf, format="PNG")
    buf.seek(0)
    return Image.open(buf)


def test_openai_vision_reasoning_model_gets_no_temperature(monkeypatch):
    import integrations.openai_vision as ov

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-vision-1234567890")
    monkeypatch.setenv("OPENAI_VISION_MODEL", "gpt-5.5")
    client = ov.OpenAIVisionClient()
    captured: dict = {}
    client._make_request = lambda url, headers, payload: (captured.update(payload) or {"choices": [{"message": {"content": "{}"}}]})
    try:
        client.analyze_screenshot(image=_tiny_png(), objective="describe", context=None)
    except Exception:  # noqa: BLE001
        pass
    assert captured, "vision client disabled in test env"
    assert "temperature" not in captured
    assert captured["max_completion_tokens"] == 2048


def test_anthropic_vision_never_sends_temperature(monkeypatch):
    import integrations.anthropic_vision as av

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-1234567890")
    client = av.AnthropicVisionClient()
    captured: dict = {}
    client._make_request = lambda url, headers, payload: (captured.update(payload) or {"content": [{"text": "{}"}]})
    try:
        client.analyze_screenshot(image=_tiny_png(), objective="describe", context=None)
    except Exception:  # noqa: BLE001
        pass
    assert captured, "vision client disabled in test env"
    assert captured["max_tokens"] == 2048
    for forbidden in ("temperature", "top_p", "top_k"):
        assert forbidden not in captured
