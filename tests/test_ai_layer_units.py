"""tests/test_ai_layer_units.py — branch coverage of the capability layer and chat retrieval helpers.

C3/C4/C7 (provider policy validation, request-parameter builders) and H6 (retrieval fallbacks).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from integrations import llm_request_params as lrp
from integrations.provider_policy import (
    KNOWN_CAPABILITY_API_TYPES,
    model_capabilities,
    validate_provider_policy,
)

REPO = Path(__file__).resolve().parent.parent
POLICY = json.loads((REPO / "config" / "llm-provider-policy.json").read_text(encoding="utf-8"))


def _doc() -> dict:
    return json.loads(json.dumps(POLICY))


# ── provider policy: retired models ───────────────────────────────────────────


def test_validation_flags_a_retired_model_in_a_provider_list_and_in_its_probe():
    doc = _doc()
    provider = doc["providers"][0]
    provider["models"] = list(provider.get("models") or []) + ["gpt-4o"]
    provider["probe"] = {"chat_probe": {"model": "deepseek-chat"}}
    problems = validate_provider_policy(doc)
    assert any("retired model(s) still listed" in p and "gpt-4o" in p for p in problems), problems
    assert any("probe.chat_probe.model 'deepseek-chat' is retired" in p for p in problems), problems


def test_validation_ignores_a_probe_without_chat_probe_or_with_a_non_dict_shape():
    doc = _doc()
    doc["providers"][0]["probe"] = {"chat_probe": {"model": "gpt-5.5"}}
    assert not any("probe.chat_probe.model" in p for p in validate_provider_policy(doc))
    doc["providers"][0]["probe"] = "not-a-dict"
    assert not any("probe.chat_probe.model" in p for p in validate_provider_policy(doc))


# ── provider policy: model_capabilities rules ─────────────────────────────────


def _rules_doc(rules) -> dict:
    doc = _doc()
    doc["model_capabilities"] = {"rules": rules}
    return doc


@pytest.mark.parametrize(
    ("rules", "fragment"),
    [
        ("not-a-list", "'model_capabilities.rules' must be a non-empty list"),
        ([], "'model_capabilities.rules' must be a non-empty list"),
        (["not-a-dict"], "must be an object"),
        (
            [{"api_type": "openai", "match": ["x*"], "max_tokens_field": "max_tokens"}],
            "has no 'id'",
        ),
        (
            [
                {
                    "id": "dup",
                    "api_type": "openai",
                    "match": ["a*"],
                    "max_tokens_field": "max_tokens",
                },
                {
                    "id": "dup",
                    "api_type": "openai",
                    "match": ["b*"],
                    "max_tokens_field": "max_tokens",
                },
            ],
            "duplicate rule id 'dup'",
        ),
        (
            [{"id": "r", "api_type": "cohere", "match": ["a*"], "max_tokens_field": "max_tokens"}],
            "is not one of",
        ),
        (
            [{"id": "r", "api_type": "openai", "match": [], "max_tokens_field": "max_tokens"}],
            "'match' must be a non-empty list",
        ),
        (
            [{"id": "r", "api_type": "openai", "match": [""], "max_tokens_field": "max_tokens"}],
            "'match' must be a non-empty list",
        ),
        (
            [{"id": "r", "api_type": "openai", "match": ["a*"], "max_tokens_field": "bogus"}],
            "max_tokens_field 'bogus' is unknown",
        ),
        (
            [
                {
                    "id": "r",
                    "api_type": "openai",
                    "match": ["a*"],
                    "max_tokens_field": "max_tokens",
                    "supports_temperature": "yes",
                }
            ],
            "supports_temperature must be a boolean when present",
        ),
    ],
)
def test_capability_rule_validation_reports_every_malformed_shape(rules, fragment):
    problems = validate_provider_policy(_rules_doc(rules))
    assert any(fragment in p for p in problems), (fragment, problems)


def test_unknown_wire_type_takes_the_conservative_contract():
    caps = model_capabilities("mystery-model", "not-a-wire-type")
    assert caps["max_tokens_field"] == "max_tokens"
    assert caps["supports_temperature"] is False and caps["reasoning_effort_field"] is None
    assert {"openai", "anthropic", "gemini"} == KNOWN_CAPABILITY_API_TYPES


# ── request parameter builders ────────────────────────────────────────────────


def test_builders_handle_missing_limits_and_explicit_temperature_none():
    assert (
        lrp.openai_chat_params(
            "nvidia/nemotron-3.5-lightning-30b-a3b", max_tokens=None, temperature=None
        )
        == {}
    )
    assert lrp.anthropic_message_params("claude-sonnet-5-5", max_tokens=None) == {}
    assert lrp.gemini_generation_config("gemini-3-flash", max_tokens=None, temperature=None) == {}
    assert (
        lrp.gemini_generation_config("gemini-3-flash", max_tokens=1500)["maxOutputTokens"] == 1500
    )


# ── chat retrieval fallbacks (H6) ─────────────────────────────────────────────


def test_guide_layer_reports_unavailable_when_the_corpus_loader_cannot_be_imported(monkeypatch):
    import sys

    import api.chat_retrieval as cr

    monkeypatch.setitem(sys.modules, "agents.etap_expert_agent", None)  # makes the import fail
    hits, prov = cr._guide_hits("short circuit")
    assert hits == [] and prov["status"] == "unavailable"


def test_kb_layer_skips_files_that_are_not_deployed(monkeypatch, tmp_path):
    import api.chat_retrieval as cr

    monkeypatch.setattr(cr, "_REPO_ROOT", tmp_path)  # neither knowledge-base file exists
    hits, prov = cr._kb_hits("short circuit current protection")
    assert hits == [] and prov["status"] == "kb_not_deployed"


def test_retrieve_for_chat_never_raises_and_falls_back_to_no_hits(monkeypatch):
    import api.chat_retrieval as cr

    def _unavailable(_question):
        return [], {"status": "unavailable", "error": "RuntimeError"}

    def _no_terms(_question):
        return [], {"status": "no_terms"}

    monkeypatch.setattr(cr, "_guide_hits", _unavailable)
    monkeypatch.setattr(cr, "_kb_hits", _no_terms)
    result = cr.retrieve_for_chat("short circuit")
    assert result.status == "no_hits" and result.block == "" and result.citations == []

    def _explode(_question):
        raise RuntimeError("retrieval exploded")

    monkeypatch.setattr(cr, "_guide_hits", _explode)
    result = cr.retrieve_for_chat("short circuit")
    assert result.status == "unavailable" and result.provenance.get("error") == "RuntimeError"
