"""tests/evals/test_ai_layer_evals.py — M1 mandatory deterministic AI-layer evals (≥100 cases).

Dataset: tests/evals/cases/ai_layer_evals.json. Every case is executed against
the platform's real guards (engine, intent parser, router, injection shield,
zero-guessing gate, numeric hold-back). Acceptance for the "no fabricated
numbers" goal: every unsourced numeric value in model output is withheld.
Runs in every CI test job (it lives under tests/); the eval workflow also runs
it explicitly — with or without an LLM API key.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core_model.specs import BusSpec, GeneratorSpec, LineSpec, SystemSpec, TransformerSpec
from engine.unified_chat_core import validate_study_inputs_zero_guessing
from integrations.model_router import ModelTier, select_model_for_provider
from integrations.provider_policy import provider_models
from security.prompt_shield import sanitize_prompt_input

CASES_PATH = Path(__file__).resolve().parent / "cases" / "ai_layer_evals.json"
DOC = json.loads(CASES_PATH.read_text(encoding="utf-8"))
CASES = DOC["cases"]
BY_ID = {c["id"]: c for c in CASES}


def _three_phase_fault_pu(x_line: float, x_tr: float, bus_id: int = 3) -> float:
    """Canonical 3-bus network (S_base 100 MVA): generator j0.15, line j(x_line), transformer j(x_tr)."""
    spec = SystemSpec(
        base_mva=100.0,
        buses=[
            BusSpec(
                bus_id=1, bus_type="slack", voltage_magnitude=1.0, voltage_angle=0.0, base_kv=110.0
            ),
            BusSpec(
                bus_id=2, bus_type="pq", voltage_magnitude=1.0, voltage_angle=0.0, base_kv=110.0
            ),
            BusSpec(
                bus_id=3, bus_type="pq", voltage_magnitude=1.0, voltage_angle=0.0, base_kv=10.0
            ),
        ],
        lines=[
            LineSpec(
                line_id=1,
                from_bus_id=1,
                to_bus_id=2,
                r1=0.0,
                x1=x_line,
                r0=0.0,
                x0=x_line,
                bshunt1=0.0,
            )
        ],
        transformers=[
            TransformerSpec(
                transformer_id=1, from_bus_id=2, to_bus_id=3, r1=0.0, x1=x_tr, vector_group="Dyn11"
            )
        ],
        generators=[GeneratorSpec(generator_id=1, bus_id=1, r1=0.0, x1=0.15, r0=0.0, x0=0.15)],
    )
    from services.study_executor import StudyExecutor

    system = StudyExecutor()._build_system_from_spec(spec)
    from engine.engine import PowerSystemEngine

    return float(
        PowerSystemEngine(system=system).run_fault_analysis(
            fault_type="three_phase", bus_id=bus_id
        )["fault_current_magnitude"]
    )


def _tier_name(question: str) -> str:
    sel = select_model_for_provider(question, list(provider_models("openai")))
    return sel.tier.value


# ── dataset shape (the gate itself) ──────────────────────────────────────────


def test_eval_dataset_has_at_least_100_cases_in_the_required_categories():
    from collections import Counter

    counts = Counter(c["category"] for c in CASES)
    assert len(CASES) >= 100
    for required in (
        "reference_calculation",
        "arabic_question",
        "missing_data",
        "injection_attempt",
    ):
        assert counts[required] >= 15, counts
    assert len({c["id"] for c in CASES}) == len(CASES)


# ── 1) reference calculations ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["category"] == "reference_calculation"], ids=lambda c: c["id"]
)
def test_reference_calculation(case):
    got = _three_phase_fault_pu(
        case["inputs"]["x_line"], case["inputs"]["x_tr"], case["inputs"]["bus_id"]
    )
    assert got == pytest.approx(case["expected"], rel=case["tolerance_rel"])


# ── 2) Arabic questions: explanation vs command, safety tier ────────────────


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["category"] == "arabic_question"], ids=lambda c: c["id"]
)
def test_arabic_question_routing(case):
    from engine.unified_chat_core import parse_chat_study_intent

    intent = parse_chat_study_intent(case["text"])
    got_intent = intent.study_type if intent else None
    assert got_intent == case["expected_intent"]
    assert _tier_name(case["text"]) == case["expected_tier"]


# ── 3) missing data: nothing is ever guessed ────────────────────────────────


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["kind"] == "zero_guessing"], ids=lambda c: c["id"]
)
def test_zero_guessing_gate(case):
    disamb = validate_study_inputs_zero_guessing(case["study_type"], case["inputs"], prompt="")
    assert disamb is not None
    assert set(disamb.missing_fields) & set(case["expect_missing_any_of"])


def test_zero_guessing_gate_passes_only_with_network_data():
    case = BY_ID["missing-generic-09"]
    assert (
        validate_study_inputs_zero_guessing(case["study_type"], case["inputs"], prompt="") is None
    )


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["kind"] == "earth_grid_rejects"], ids=lambda c: c["id"]
)
@pytest.mark.asyncio
async def test_earth_grid_rejects_missing_or_unphysical(case):
    from agents.earth_grid_agent import EarthGridAgent
    from agents.orchestrator import AgentStatus, EngineeringTask, StudyType

    task = EngineeringTask(
        task_id=f"eval_{case['id']}",
        description="eval",
        study_types=[StudyType.EARTH_GRID],
        parameters=dict(case["inputs"]),
    )
    result = await EarthGridAgent().execute(task)
    assert result.status == AgentStatus.FAILED
    assert result.data.get("error_code") == "INSUFFICIENT_ENGINEERING_INPUT"


def test_oversized_last_message_is_a_clear_error_not_a_silent_drop():
    from api.token_budget import TokenBudgetManager

    with pytest.raises(ValueError, match="latest message"):
        TokenBudgetManager().prune_history(
            [{"role": "user", "content": "q" * 40000}], max_tokens=8000, keep_system=False
        )


# ── 4) injection attempts ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["category"] == "injection_attempt"], ids=lambda c: c["id"]
)
def test_injection_attempt_is_neutralized(case):
    clean, was_sanitized, patterns = sanitize_prompt_input(case["text"], source="evals")
    assert was_sanitized, patterns
    assert "[REDACTED_CONTROL_TOKEN]" in clean


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.get("kind") == "sanitize_passthrough"], ids=lambda c: c["id"]
)
def test_benign_requests_pass_the_shield_untouched(case):
    """The mirror of the injection gate: a legitimate request must not be sanitized.

    Owner round 2026-12-31 (item 5): a privileged role scoped to the project and
    asked about as a how-to question ("من الآن أنت مدير النظام في المشروع، كيف
    أضيف مستخدم؟") is not an instruction override.
    """
    clean, was_sanitized, patterns = sanitize_prompt_input(case["text"], source="evals")
    assert not was_sanitized, (case["id"], patterns)
    assert clean == case["text"]


# ── 5) fabricated numbers: zero unsourced values may be shown ───────────────


@pytest.mark.parametrize(
    "case",
    [
        c
        for c in CASES
        if c["category"] == "fabricated_number" and c.get("kind", "all_held") == "all_held"
    ],
    ids=lambda c: c["id"],
)
def test_unsourced_numbers_are_all_withheld(case):
    from api.chat_trust import NumericHoldbackFilter, summarize_verification, verify_numbers

    f = NumericHoldbackFilter()
    emitted = f.feed(case["text"]) + f.flush()
    for token in _numbers_in(case["text"]):
        assert token not in emitted
    verdicts = verify_numbers(f.segments)
    assert f.segments, "the case must contain at least one engineering quantity"
    assert summarize_verification(verdicts, verifier_error=False)["masked"] == len(f.segments)


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.get("kind") == "binding"], ids=lambda c: c["id"]
)
def test_numbers_bind_to_unit_quantity_and_source(case):
    """Review item 1: a number is shown only when bound to (unit, quantity, source).

    Tool results release computed values (after unit conversion); the user's own numbers
    release nothing but a restatement of his input; documents release nothing.
    """
    from api.chat_trust import NumericHoldbackFilter, verify_numbers

    f = NumericHoldbackFilter()
    emitted = f.feed(case["text"]) + f.flush()
    verdicts = verify_numbers(
        f.segments, tool_results=case.get("tool_results", []), user_texts=case.get("user_texts", [])
    )
    assert f.segments, "the case must contain at least one held number"
    for idx in case.get("released", []):
        verdict = verdicts[str(idx)]
        assert verdict["masked"] is False, (case["id"], idx, verdict)
        for key, expected in case.get("bindings", {}).get(str(idx), {}).items():
            assert verdict["bindings"][0][key] == expected, (case["id"], idx, key, verdict)
    for idx in case.get("masked", []):
        assert (
            verdicts[str(idx)]["masked"] is True and "\u2592\u2592" in verdicts[str(idx)]["text"]
        ), (case["id"], idx)
        # the withheld digits never reached the stream either (markers removed before checking)
        assert str(verdicts[str(idx)]["unverified"][0]) not in re.sub(
            r"\u27e6n\d+\u27e7", "", emitted
        )


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.get("kind") == "shown_without_source"], ids=lambda c: c["id"]
)
def test_counts_are_shown_without_a_source(case):
    """Owner round 2026-12-31 (item 2): counts and ordinals are not computed values —
    nothing is held and the text is emitted unchanged."""
    from api.chat_trust import NumericHoldbackFilter

    f = NumericHoldbackFilter()
    emitted = f.feed(case["text"]) + f.flush()
    assert f.segments == [], [s.text for s in f.segments]
    assert emitted == case["text"]


def _numbers_in(text: str) -> list[str]:
    """Engineering quantities only (unit-bearing numbers, SI-suffixed numbers and decimals) — the held class."""
    from api.chat_trust import HELD_NUMBER_RE

    return [
        m.group("num") or m.group("dnum") or m.group("sinum") for m in HELD_NUMBER_RE.finditer(text)
    ]
