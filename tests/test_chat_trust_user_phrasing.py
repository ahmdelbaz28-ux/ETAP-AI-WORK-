"""tests/test_chat_trust_user_phrasing.py — owner round 2027-01-01, item 2 (over-blocking).

The owner's evidence: a user's own "25 kA bolted fault current and 0.2 s clearing time"
had its 0.2 withheld, and so had "50 Hz", "400 V" and "208 V to 15 kV". Reproduced on main
before the fix — a user input was only restatable when it was written exactly like the
answer (same unit spelling and case, same word order, same decimal mark):

    "50 HZ / 400 v"                     → answer "50 Hz and 400 V" masked (unit symbols are case-sensitive)
    "15 kilovolts", "15 kv"             → "15 kV" masked (no word forms / other case)
    "0,2 s"                             → "0.2 s" masked (decimal comma read as a group separator)
    "فولت 400 وهرتز 50"                 → masked (unit before the number is not seen at all)
    "pf 0.85"                           → "0.85 pf" masked
    "… and the clearing time is 0.2 s"  → "0.2 s clearing time" masked: the noun before the answer's
                                           number ("fault current") was taken as ITS quantity

What stays withheld is pinned here too: a user's number reused for another quantity or
unit, a value the user did not write, and a noun that contradicts its unit.
"""

from __future__ import annotations

from typing import Any, Sequence

import pytest

import api.chat_trust as ct
from api.chat_trust import NumericHoldbackFilter, apply_release, verify_numbers


def _run(text: str, **kw: Any) -> tuple[str, list, dict]:
    f = NumericHoldbackFilter()
    emitted = f.feed(text) + f.flush()
    verdicts = verify_numbers(f.segments, **kw)
    final, _ = apply_release(emitted, verdicts)
    return final, f.segments, verdicts


def _tool(name: str, value: float) -> dict[str, Any]:
    return {"name": name, "result": {name: value}}


# ── the owner's evidence ─────────────────────────────────────────────────────


def test_users_clearing_time_is_shown_when_the_answer_rephrases_the_sentence():
    text = "25 kA bolted fault current and 0.2 s clearing time"
    final, _, verdicts = _run(text, user_texts=["The fault current is 25 kA bolted and the clearing time is 0.2 s"])
    assert final == text
    assert [verdicts[k]["bindings"][0]["source"] for k in sorted(verdicts)] == ["user_input", "user_input"]


@pytest.mark.parametrize(
    ("answer", "user"),
    [
        ("The system operates at 50 Hz and 400 V.", "50 Hz, 400 V"),
        ("The system operates at 50 Hz and 400 V.", "50 HZ / 400 v"),
        ("The system operates at 50 Hz and 400 V.", "50Hz and 400V"),
        ("The transformer steps 208 V to 15 kV.", "208V to 15kV"),
        ("The transformer steps 208 V to 15 kV.", "from 208 volts up to 15 kilovolts"),
        ("The transformer steps 208 V to 15 kV.", "208 volt to 15 kv"),
    ],
)
def test_fifty_hertz_four_hundred_volt_and_the_transformer_ratio_in_any_spelling(answer: str, user: str):
    assert _run(answer, user_texts=[user])[0] == answer


# ── every other phrasing ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("answer", "user"),
    [
        ("The clearing time is 0.2 s.", "0,2 s"),  # decimal comma
        ("The clearing time is 0.2 s.", "0.2s"),  # no space
        ("The clearing time is 0.2 s.", "٠٫٢ ثانية"),  # Arabic-Indic digits and decimal mark
        ("The load is 75 kW at 0.85 pf.", "75 kW, pf 0.85"),  # unit before the number
        ("The load is 75 kW at 0.85 power factor.", "75 kilowatts and power factor 0.85"),
        ("The motor is 100 hp.", "100 HP"),
        ("The impedance is 0.08 pu.", "0.08 per unit"),
        ("The cable is 185 mm².", "185 mm2"),
        ("The current is 1,200 A.", "1200 A"),  # group separators
        ("الجهد 400 فولت والتردد 50 هرتز.", "الجهد ٤٠٠ فولت والتردد ٥٠ هرتز"),
        ("الجهد 400 فولت والتردد 50 هرتز.", "400V 50Hz"),
        ("تيار القصر 25 kA وزمن الفصل 0.2 s", "25 كيلو أمبير وزمن الفصل ٠٫٢ ثانية"),
    ],
)
def test_user_inputs_in_arabic_or_english_phrasing_are_shown(answer: str, user: str):
    assert _run(answer, user_texts=[user])[0] == answer


def test_an_arabic_unit_written_before_its_number_is_a_user_input():
    sources = ct._user_sources(["فولت 400 وهرتز 50"])
    assert [(s.value, s.unit) for s in sources] == [(400.0, "V"), (50.0, "Hz")]
    assert _run("الجهد 400 فولت والتردد 50 هرتز.", user_texts=["فولت 400 وهرتز 50"])[0] == (
        "الجهد 400 فولت والتردد 50 هرتز."
    )


def test_unit_symbols_resolve_case_insensitively_only_when_unambiguous():
    assert ct._canonical_unit("HZ") == ct._canonical_unit("Hz")
    assert ct._canonical_unit("v") == ct._canonical_unit("V")
    assert ct._canonical_unit("kv") == ct._canonical_unit("kV")
    assert ct._canonical_unit("mV") != ct._canonical_unit("MV")
    assert ct._canonical_unit("mV")[1] == "mV" and ct._canonical_unit("MV")[1] == "MV"


def test_a_decimal_comma_is_a_decimal_mark_not_a_group_separator():
    assert ct._token_value("0,2") == 0.2
    assert ct._token_value("1,200") == 1200
    assert ct._decimals("0,2") == 1


# ── the quantity of a number whose preceding noun belongs to the previous number ──


def test_a_noun_that_contradicts_the_unit_is_not_the_numbers_quantity():
    assert ct._held_quantity("25 kA bolted fault current and ", " clearing time", "time") == "arc_duration"
    assert ct._held_quantity("The fault current is ", " at the bus", "energy_density") == ct._QUANTITY_CONFLICT
    # per-unit, percent and angle measure any quantity
    assert ct._held_quantity("bus 2 voltage is ", " at the slack", "per_unit") == "voltage"
    assert ct._held_quantity("voltage is ", " degrees", "angle") == "voltage"


# ── what stays withheld ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("answer", "user"),
    [
        ("The current is 400 A.", "voltage 400 V"),  # another quantity AND another unit
        ("The voltage is 0.4 kV.", "current 0.4 kA"),
        ("The current is 0.2 A.", "clearing time 0.2 s"),
        ("The clearing time is 0.3 s.", "0.2 s"),  # a value the user did not write
        ("The voltage is 400 V.", "400 A"),
        ("The load is 75 kW at 0.92 pf.", "pf 0.85"),  # not the value the user wrote
        ("At a working distance of 17.9 inches.", "working distance 455 mm"),  # a conversion is computed
        ("The current is 1,200 A.", "1.2 kA"),
    ],
)
def test_numbers_the_user_did_not_write_stay_withheld(answer: str, user: str):
    final, _, verdicts = _run(answer, user_texts=[user])
    assert final != answer, (answer, user)
    assert all(v["masked"] for v in verdicts.values())


def test_a_current_sentence_cannot_release_an_incident_energy_tool_value():
    """The tool's 8.3 cal/cm² is an incident energy; the same number called a current is not it."""
    final, _, verdicts = _run(
        "Incident energy is 8.3 cal/cm². The fault current is 8.3 cal/cm².",
        tool_results=[_tool("incident_energy_cal_cm2", 8.3)],
    )
    assert verdicts["1"]["masked"] is False
    assert verdicts["2"]["masked"] is True, final


def test_a_converted_tool_value_is_computed_not_restated():
    """The tool reports cal/cm²; the answer's J/cm² figure is a conversion the user never saw."""
    final, _, verdicts = _run(
        "Incident energy is 8.3 J/cm².",
        tool_results=[_tool("incident_energy_cal_cm2", 8.3)],
    )
    assert verdicts["1"]["masked"] is True, final


def test_an_answer_without_any_user_input_never_shows_a_number_as_verified():
    """Without any user input a general-knowledge value is shown only with the owner's label
    «معلومة عامة غير متحققة» (owner decision 2027-01-02); every other number stays withheld."""
    final, _, verdicts = _run("The system operates at 50 Hz and 400 V.")
    assert final == f"The system operates at 50 Hz [{ct.GENERAL_LABEL}] and 400 V [{ct.GENERAL_LABEL}]."
    assert all(v["masked"] is False and v["bindings"][0]["kind"] == "general" for v in verdicts.values())
    final, _, verdicts = _run("The fault current is 12.5 kA and the power is 2.5 MW.")
    assert final != "The fault current is 12.5 kA and the power is 2.5 MW."
    assert all(v["masked"] for v in verdicts.values())


def test_shown_cases_of_the_eval_dataset(user_texts: Sequence[str] = ()) -> None:
    """The two directions in one place: shown when the user wrote it, withheld otherwise."""
    answer = "The transformer steps 208 V to 15 kV."
    assert _run(answer, user_texts=["208 V to 15 kV"])[0] == answer
    assert _run(answer)[0] != answer


# ── the normative reference draft: nothing enabled without an engineer ─────────


def test_the_reference_draft_enables_nothing_and_lists_the_pending_constants():
    """Owner round 2027-01-01 (item 2): source + edition for every value, enabled only what can
    be verified from an available source. No standard text is available to the agent, so the
    draft carries the code's constants with the citation the code makes and waits for an
    engineer — it never names a reviewer."""
    import json
    from pathlib import Path

    raw = json.loads(
        (Path(__file__).resolve().parent.parent / "config" / "normative_reference_values.json")
        .read_text(encoding="utf-8")
    )
    assert raw["values"] == []
    assert ct.load_reference_values() == []  # the loader reads nothing from the draft section
    pending = raw["pending_engineer_review"]
    assert pending
    assert len({entry["id"] for entry in pending}) == len(pending)
    for entry in pending:
        assert entry["status"] == "بانتظار مهندس"
        assert entry["candidate_source"] and entry["version"] and entry["used_in"]
        assert "not checked against the licensed standard" in entry["candidate_source"]
        assert not {"reviewed_by", "reviewed_on"} & set(entry)  # no invented approval
        assert isinstance(entry["value"], (int, float)) and not isinstance(entry["value"], bool)
