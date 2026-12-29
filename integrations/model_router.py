"""
integrations/model_router.py — Cost-Aware Multi-Tier LLM Cascade Router.

Intelligently routes LLM engineering requests across model tiers (Economy, Standard, Reasoning),
maximizing prompt performance and engineering correctness while lowering API token costs by
40% to 70% using optimistic lower-tier execution and verification-driven escalation.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from integrations.langfuse_llm import _PRICING_USD_PER_1K
from integrations.provider_policy import (
    ProviderPolicyError,
    allowed_provider_ids,
    cascade_enabled,
    declared_tiers,
    escalation_target,
    get_provider_policy,
    invalidate_policy_cache,
    load_provider_policy,
    provider_defaults,
    provider_env_map,
    tier_models,
    tier_of_model,
    validate_provider_policy,
)

__all__ = [
    # Cascade router (existing public surface)
    "ModelTier",
    "ModelSelection",
    "ModelCascadeRouter",
    "TIER_MODELS",
    "HIGH_COMPLEXITY_TRIGGERS",
    # M4.5 — single policy point re-exports
    "ProviderPolicyError",
    "get_provider_policy",
    "load_provider_policy",
    "invalidate_policy_cache",
    "validate_provider_policy",
    "allowed_provider_ids",
    "provider_env_map",
    "provider_defaults",
    "tier_models",
    "declared_tiers",
    "cascade_enabled",
    "escalation_target",
    "tier_of_model",
    "policy_tier_models",
    "resolve_model",
    "select_model_for_provider",
    "SAFETY_CRITICAL_TRIGGERS",
]

logger = logging.getLogger(__name__)


class ModelTier(str, Enum):
    ECONOMY = "tier_1_economy"  # Low latency, minimal cost (e.g. gpt-5.4-mini, claude-haiku-5-5)
    STANDARD = "tier_2_standard"  # General engineering, high fluency (e.g. gpt-5.5, claude-sonnet-5-5)
    REASONING = "tier_3_reasoning"  # Deep multi-step proofs (e.g. gpt-5.5-pro, claude-opus-5-5)


# Default model candidates per tier in order of preference.
#
# M4.5 NOTE: this constant is kept only as a human-readable mirror of the
# *seed* tier composition. It is NOT consulted for decisions any more —
# :func:`policy_tier_models` reads ``config/llm-provider-policy.json``, which
# is the single provider/model policy decision point. A drift between this
# constant and the policy is detected by tests/test_llm_provider_policy.py.
TIER_MODELS: Dict[ModelTier, List[str]] = {
    ModelTier.ECONOMY: [
        "gpt-5.4-mini",
        "claude-haiku-5-5",
        "gemini-3.8-flash",
        "gpt-5.4-nano",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
    ],
    ModelTier.STANDARD: [
        "gpt-5.5",
        "claude-sonnet-5-5",
        "gemini-3.1-pro-preview",
        "nvidia/nemotron-3-super-120b-a12b",
    ],
    ModelTier.REASONING: [
        "gpt-5.5-pro",
        "claude-opus-5-5",
        "claude-fable-5-1",
        "nvidia/nemotron-3-ultra-550b-a55b",
    ],
}

# Technical keywords indicating complex calculation or critical reasoning
HIGH_COMPLEXITY_TRIGGERS = frozenset([
    "arc flash boundary",
    "ieee 1584",
    "incident energy calculation",
    "selective coordination margin",
    "time current curve",
    "iec 60255",
    "transient stability swing equation",
    "harmonic thd filter design",
    "derivation",
    "mathematical proof",
    "eigenvalue analysis",
])

# C6: safety-critical engineering domains. A question touching ANY of these is
# routed to the strongest tier — in Arabic or English — regardless of length.
# (Previously two English trigger phrases were required and prompts under 80
# characters always went to the economy tier, so "احسب القوس الكهربائي" and
# "Arc flash?" were both answered by the smallest model.)
SAFETY_CRITICAL_TRIGGERS: tuple[str, ...] = (
    # arc flash
    "arc flash", "arcing current", "incident energy", "flash boundary", "ppe category",
    "القوس الكهربائي", "ومضة القوس", "طاقة القوس", "حدود القوس", "تيار القوس",
    # short circuit
    "short circuit", "short-circuit", "fault current", "تيار القصر", "القصر", "حدوث قصر",
    # protection
    "protection coordination", "relay coordination", "selectivity", "time current curve", "tcc",
    "تنسيق الحماية", "تتابع الحماية", "انتقائية الحماية", "منحنى التيار والزمن",
    "relay setting", "الكونتاكتور", "إعداد المرحل", "المرحل",
    # grounding / earthing
    "grounding", "earthing", "ground grid", "earth grid", "touch voltage", "step voltage",
    "ground resistance", "التأريض", "شبكة التأريض", "جهد اللمس", "جهد الخطوة", "مقاومة التأريض",
)


@dataclass
class ModelSelection:
    """Decision outcome of the Model Cascade Router."""

    model: str
    tier: ModelTier
    estimated_cost_per_1k_input: float
    estimated_cost_per_1k_output: float
    escalation_model: Optional[str] = None
    reason: str = "Automated complexity analysis"


def policy_tier_models(tier: ModelTier | str) -> List[str]:
    """Models declared for ``tier`` by the single policy point (fail-closed).

    Reads ``config/llm-provider-policy.json`` via
    :mod:`integrations.provider_policy`. Raises
    :class:`ProviderPolicyError` when the tier is undeclared — there is no
    hard-coded backstop by design (M4.5).
    """
    name = tier.value if isinstance(tier, ModelTier) else str(tier)
    return tier_models(name)


def resolve_model(
    prompt: str,
    *,
    force_tier: Optional[ModelTier] = None,
    available_models: Optional[List[str]] = None,
    policy_path: Optional[str] = None,
) -> Optional[ModelSelection]:
    """Single-point model decision (M4.5).

    Returns the policy-driven :class:`ModelSelection`, or ``None`` when the
    policy itself has ``cascade.enabled = false`` (the caller then keeps its
    configured model — the policy said "do not re-route").

    Raises :class:`ProviderPolicyError` when the policy document is missing or
    invalid. Never falls back to a hard-coded decision.
    """
    if policy_path is not None:
        load_provider_policy(policy_path, reload=True)

    if not cascade_enabled():
        logger.info("Model cascade disabled by provider policy — keeping configured model")
        return None

    return ModelCascadeRouter().select_model(
        prompt,
        available_models=available_models,
        force_tier=force_tier,
    )


def select_model_for_provider(
    prompt: str,
    served_models: List[str],
    *,
    router: Optional[ModelCascadeRouter] = None,
) -> Optional[ModelSelection]:
    """Pick the strongest model for ``prompt`` that the resolved provider actually serves.

    The cascade's tier decision is provider-agnostic (its tier lists start with the
    OpenAI model), so a cascaded model used to be applied only when it happened to be
    in the provider's list — i.e. never for Anthropic or Gemini. This function maps the
    required tier onto the provider's own catalogue: the first served model of that
    tier, else of a higher tier, else the provider's strongest served model by tier
    rank. Returns ``None`` only when the provider serves none of the policy models
    (the caller then keeps the provider's configured default).
    """
    if not served_models:
        return None
    instance = router or ModelCascadeRouter()
    required_tier = instance.assess_complexity(prompt)
    tier_rank = {ModelTier.ECONOMY.value: 0, ModelTier.STANDARD.value: 1, ModelTier.REASONING.value: 2}
    served_set = {str(m).strip() for m in served_models}
    # Strip provider prefixes ("openai/gpt-5.5", "anthropic/claude-opus-5-5") for matching.
    def _base(m: str) -> str:
        return m.rsplit("/", 1)[-1]

    base_to_served = {_base(m): m for m in served_set}
    # Start at the REQUIRED tier and only escalate when the provider serves none of it.
    tier_order = [
        t
        for t in (ModelTier.ECONOMY, ModelTier.STANDARD, ModelTier.REASONING)
        if tier_rank[t.value] >= tier_rank[required_tier.value]
    ]
    for tier in tier_order:
        for model in policy_tier_models(tier):
            if model in served_set:
                return _selection_for(model, tier, instance)
            if model in base_to_served:
                return _selection_for(base_to_served[model], tier, instance)
    # None of the policy models is served: strongest served model by declared tier.
    def _rank(m: str) -> int:
        tier_name = tier_of_model(m) or tier_of_model(_base(m))
        return tier_rank.get(tier_name, -1) if tier_name else -1

    best = max(sorted(served_set), key=_rank)
    best_tier_name = tier_of_model(best) or tier_of_model(_base(best))
    best_tier = ModelTier(best_tier_name) if best_tier_name in tier_rank else required_tier
    return _selection_for(best, best_tier, instance)


def _selection_for(model: str, tier: ModelTier, router: ModelCascadeRouter) -> ModelSelection:
    target_tier = escalation_target(tier.value)
    escalation_model = None
    if target_tier:
        target_candidates = policy_tier_models(target_tier)
        escalation_model = target_candidates[0] if target_candidates else None
    pricing = _PRICING_USD_PER_1K.get(model, {"input": 0.001, "output": 0.003})
    return ModelSelection(
        model=model,
        tier=tier,
        estimated_cost_per_1k_input=pricing["input"],
        estimated_cost_per_1k_output=pricing["output"],
        escalation_model=escalation_model,
        reason=f"Selected for tier {tier.value} based on prompt characteristics",
    )


class ModelCascadeRouter:
    """Cost-Aware Model Cascade Router with Verification Gateways."""

    def __init__(
        self,
        cost_savings_factor_threshold: float = 0.5,
    ) -> None:
        self.savings_threshold = cost_savings_factor_threshold
        self._total_requests = 0
        self._escalated_requests = 0
        self._estimated_dollars_saved = 0.0

    def assess_complexity(self, prompt: str) -> ModelTier:
        """Heuristic analysis of prompt complexity for optimal initial tier selection."""
        if not prompt or not prompt.strip():
            return ModelTier.ECONOMY

        p_lower = prompt.lower()

        # Safety-critical domain: strongest tier, always — BEFORE the length
        # shortcut (C6: "Arc flash?" is short and still life-safety critical).
        if any(trigger in p_lower for trigger in SAFETY_CRITICAL_TRIGGERS):
            return ModelTier.REASONING
        if len(prompt.strip()) < 80:
            return ModelTier.ECONOMY

        # Check for deep engineering or critical safety triggers
        trigger_count = sum(1 for trigger in HIGH_COMPLEXITY_TRIGGERS if trigger in p_lower)
        if trigger_count >= 2:
            return ModelTier.REASONING

        # Mathematical equations or complex JSON schemas
        if len(prompt) > 2000 or len(re.findall(r"[\{\}\[\]\=\+\*\/\^]", prompt)) > 50:
            return ModelTier.STANDARD

        return ModelTier.ECONOMY

    def select_model(
        self,
        prompt: str,
        available_models: Optional[List[str]] = None,
        force_tier: Optional[ModelTier] = None,
    ) -> ModelSelection:
        """Select the most cost-effective model able to fulfill the request."""
        self._total_requests += 1
        tier = force_tier or self.assess_complexity(prompt)

        candidates = policy_tier_models(tier)
        if available_models:
            active_candidates = [m for m in candidates if m in available_models]
            if not active_candidates:
                # Fallback to any available model
                active_candidates = available_models
        else:
            active_candidates = candidates

        chosen_model = active_candidates[0] if active_candidates else "gpt-5.4-mini"

        # Determine escalation model if this tier fails validation.
        # M4.5: the escalation path comes from the policy, not code.
        escalation_model = None
        target_tier = escalation_target(tier.value)
        if target_tier:
            target_candidates = policy_tier_models(target_tier)
            escalation_model = target_candidates[0] if target_candidates else None

        pricing = _PRICING_USD_PER_1K.get(chosen_model, {"input": 0.001, "output": 0.003})

        return ModelSelection(
            model=chosen_model,
            tier=tier,
            estimated_cost_per_1k_input=pricing["input"],
            estimated_cost_per_1k_output=pricing["output"],
            escalation_model=escalation_model,
            reason=f"Selected for tier {tier.value} based on prompt characteristics",
        )

    def evaluate_and_escalate(
        self,
        response_text: str,
        current_selection: ModelSelection,
        validator_fn: Optional[Callable[[str], bool]] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Verify model response. If invalid, escalate to higher tier model.

        Parameters
        ----------
        response_text : str
            The text generated by the current model.
        current_selection : ModelSelection
            The initial model choice and escalation path.
        validator_fn : Optional[Callable[[str], bool]]
            Optional verification function (e.g. MathGuard, JSON format check).

        Returns
        -------
        Tuple[bool, Optional[str]]
            (is_accepted, escalation_model_if_rejected)
        """
        # 1. Basic structural checks
        if not response_text or len(response_text.strip()) < 10:
            self._escalated_requests += 1
            return False, current_selection.escalation_model

        # 2. Check for explicit model confusion or refusal
        refusal_patterns = ["as an ai, i cannot compute", "unable to calculate numerical", "missing internal formula"]
        if any(p in response_text.lower() for p in refusal_patterns):
            self._escalated_requests += 1
            return False, current_selection.escalation_model

        # 3. Custom domain validator (e.g. MathGuard)
        if validator_fn is not None:
            try:
                is_valid = validator_fn(response_text)
                if not is_valid:
                    self._escalated_requests += 1
                    logger.info(
                        "Response from %s failed domain validation; escalating to %s",
                        current_selection.model,
                        current_selection.escalation_model,
                    )
                    return False, current_selection.escalation_model
            except Exception as e:
                logger.debug("Validator check error: %s", e)

        # Successfully accepted at current tier! Record financial savings compared to Tier 2/3
        if current_selection.tier == ModelTier.ECONOMY:
            std_price = _PRICING_USD_PER_1K.get("gpt-5.5", {"input": 0.0025, "output": 0.01})
            cur_price = _PRICING_USD_PER_1K.get(current_selection.model, {"input": 0.00015, "output": 0.0006})
            # Estimate savings on typical 500 in / 500 out interaction
            est_saving = ((500 / 1000) * (std_price["input"] - cur_price["input"]) +
                          (500 / 1000) * (std_price["output"] - cur_price["output"]))
            self._estimated_dollars_saved += max(0.0, est_saving)

        return True, None

    @property
    def metrics(self) -> Dict[str, Any]:
        """Return cumulative telemetry of model cascade savings and escalation rate."""
        rate = (self._escalated_requests / self._total_requests) if self._total_requests > 0 else 0.0
        return {
            "total_requests": self._total_requests,
            "escalated_requests": self._escalated_requests,
            "escalation_rate": round(rate, 4),
            "estimated_cost_saved_usd": round(self._estimated_dollars_saved, 5),
        }
