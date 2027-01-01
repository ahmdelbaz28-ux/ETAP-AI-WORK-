"""tests/test_chat_trust_bypasses.py — closing the numeric-holdback bypasses.

Owner directive (2026-12-31 closure round), all verified fail-first against
api/chat_trust.py before the fix:

1. English word numbers: "forty cal/cm²" passed unverified (no digit lexicon).
2. Arabic word numbers: "أربعون كالوري" passed unverified.
3. Cable cross-section notation: "5x25 mm" passed unverified (the \\w lookbehind
   treats the "x"-joined compound as a word, so its numbers are never held).
4. Relay settings that look like years: "Pickup = 2025" passed unverified (the
   bare-year designation heuristic exempts any 1900-2099 integer without a unit).
"""

from __future__ import annotations

import api.chat_trust as ct
from api.chat_trust import NumericHoldbackFilter, apply_release, verify_numbers


def _run(text, *, tool_results=(), user_texts=()):
    f = NumericHoldbackFilter()
    emitted = f.feed(text) + f.flush()
    verdicts = verify_numbers(f.segments, tool_results=tool_results, user_texts=user_texts)
    final, _ = apply_release(emitted, verdicts)
    return final, f.segments


TOOL_WITH_40_CAL = [{"name": "arc", "result": {"incident_energy_cal_cm2": 40.0}}]
TOOL_WITH_CABLE = [{"name": "cable", "result": {"cores": 5, "cross_section_mm2": 25}}]
TOOL_WITH_PICKUP = [{"name": "relay", "result": {"pickup_current_a": 2025.0}}]


# ── 1) English word numbers ──────────────────────────────────────────────────


def test_english_word_number_with_unit_is_held_and_masked_without_source():
    out, segs = _run("The incident energy is forty cal/cm².")
    assert segs, "'forty cal/cm²' must be held as a numeric segment"
    assert "forty" not in out, "an unverified word number must not pass through"
    assert ct.MASK in out


def test_english_word_number_released_when_a_tool_source_owns_the_value():
    out, _ = _run(
        "The incident energy is forty cal/cm².",
        tool_results=TOOL_WITH_40_CAL,
    )
    assert "forty" in out, "a word number bound to a tool result must be released"


def test_english_word_number_composition_twenty_five():
    out, segs = _run("The boundary is twenty-five mm.")
    assert segs and ct.MASK in out


# ── 2) Arabic word numbers ───────────────────────────────────────────────────


def test_arabic_word_number_is_held_and_masked_without_source():
    out, segs = _run("الطاقة الحادثة هي أربعون كالوري لكل سنتيمتر مربع.")
    assert segs, "'أربعون' must be held as a numeric segment"
    assert "أربعون" not in out
    assert ct.MASK in out


def test_arabic_word_number_released_when_a_tool_source_owns_the_value():
    out, _ = _run(
        "الطاقة الحادثة هي أربعون كالوري لكل سنتيمتر مربع.",
        tool_results=TOOL_WITH_40_CAL,
    )
    assert "أربعون" in out


def test_arabic_composed_number_with_waw_connector():
    # held; without a source it is general information in a general explanation (owner 2027-01-02)
    out, segs = _run("المسافة خمسة وعشرون مترًا.")
    assert segs and ct.GENERAL_LABEL in out and "خمسة وعشرون متر" in out


# ── 3) cable N×M cross-section notation ─────────────────────────────────────


def test_cable_designation_5x25_is_held_and_masked_without_source():
    out, segs = _run("The cable is 5x25 mm.")
    assert segs, "'5x25 mm' must be held as a numeric segment"
    assert "5x25" not in out
    assert ct.MASK in out


def test_cable_designation_released_when_tool_owns_both_numbers():
    out, _ = _run(
        "The cable is 5x25 mm.",
        tool_results=TOOL_WITH_CABLE,
    )
    assert "5x25" in out, "both numbers bound to a tool result → the designation is released"


# ── 4) year-looking relay settings ───────────────────────────────────────────


def test_pickup_equals_2025_is_held_not_exempted_as_a_year():
    out, segs = _run("Pickup = 2025")
    assert segs, "a value assigned after '=' is a setting, not a year designation"
    assert "2025" not in out
    assert ct.MASK in out


def test_pickup_2025_released_when_tool_owns_the_value():
    """With the unit stated and a tool source owning the value, the setting releases."""
    out, _ = _run("Pickup = 2025 A", tool_results=TOOL_WITH_PICKUP)
    assert "2025" in out


def test_actual_year_reference_stays_exempt():
    """A genuine bare year mention (no assignment, no unit) must NOT be held."""
    out, segs = _run("The guide was published in 2019.")
    assert not any("2019" in s.text for s in segs), "a plain year mention stays a designation"
    assert "2019" in out
