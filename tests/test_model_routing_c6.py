"""tests/test_model_routing_c6.py — safety-critical routing per provider (Arabic + English)."""

from __future__ import annotations

import pytest

from integrations.model_router import ModelCascadeRouter, ModelTier, select_model_for_provider
from integrations.provider_policy import provider_models

SAFETY_QUESTIONS = [
    "Arc flash study for the main switchgear",
    "Arc flash?",
    "احسب القوس الكهربائي للمحطة",
    "what is the short circuit current at bus 2?",
    "ما هو تيار القصر؟",
    "protection coordination between relay R1 and R2",
    "تنسيق الحماية بين المرحلين",
    "touch voltage of the ground grid",
    "جهد اللمس في شبكة التأريض",
]
PLAIN_QUESTIONS = ["what is a bus", "اشرح لي الفرق بين القدرة الفعالة والغير فعالة", "hello"]


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "nvidia"])
@pytest.mark.parametrize("question", SAFETY_QUESTIONS)
def test_safety_questions_use_the_strongest_served_tier(provider, question):
    served = list(provider_models(provider))
    sel = select_model_for_provider(question, served)
    assert sel.model in served
    assert sel.tier == ModelTier.REASONING or provider == "gemini"
    if provider == "gemini":
        # Gemini declares no reasoning-tier model: its strongest served tier is standard.
        assert sel.tier == ModelTier.STANDARD


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "nvidia"])
@pytest.mark.parametrize("question", PLAIN_QUESTIONS)
def test_plain_questions_use_the_economy_tier(provider, question):
    served = list(provider_models(provider))
    sel = select_model_for_provider(question, served)
    assert sel.model in served
    assert sel.tier == ModelTier.ECONOMY


def test_router_assess_complexity_short_safety_prompt_is_reasoning():
    router = ModelCascadeRouter()
    assert router.assess_complexity("Arc flash?") == ModelTier.REASONING
    assert router.assess_complexity("what is a bus") == ModelTier.ECONOMY


def test_no_served_policy_model_keeps_provider_default():
    # No policy model is served: the provider's own served model is kept — a policy model the
    # provider does not serve is never injected (the former assertion was always true).
    sel = select_model_for_provider("Arc flash?", ["custom-unknown-model"])
    assert sel is not None and sel.model == "custom-unknown-model"
    assert select_model_for_provider("Arc flash?", []) is None
    sel = select_model_for_provider("Arc flash?", ["custom-unknown-model", "gpt-5.4-mini"])
    assert sel.model == "gpt-5.4-mini"
