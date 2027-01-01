"""tests/test_chat_trust_round2.py — owner round 2026-12-31, items 1 and 2 of api/chat_trust.py.

Item 1 (values that passed unverified — must be held and masked without a source):
    fractions ("half a second", "نص ثانية"), approximations ("about a dozen cal/cm²"),
    SI suffix letters ("1.2k A") — in Arabic and English.

Item 2 (over-blocking — owner decision):
    * the user's own input is shown when the model restates it (same value + unit);
    * counts and ordinals are shown ("3 iterations", "ثلاثة محولات", "المحول 3");
    * a normative value is shown ONLY from the reviewed reference file
      (source + version), and it is then labelled «قيمة مرجعية»;
    * a computed project result is shown ONLY from a tool.
Every direction is proven: zero leakage, and the allowed values do appear.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import api.chat_trust as ct
from api.chat_trust import NumericHoldbackFilter, apply_release, verify_numbers


def _run(text: str, **kw: Any) -> tuple[str, list, dict]:
    f = NumericHoldbackFilter()
    emitted = f.feed(text) + f.flush()
    verdicts = verify_numbers(f.segments, **kw)
    final, _ = apply_release(emitted, verdicts)
    return final, f.segments, verdicts


# ── item 1: fractions ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, needle",
    [
        ("The relay operates in half a second.", "half a second"),
        ("Clearing time: a half second.", "a half second"),
        ("The delay is a quarter of a second.", "a quarter of a second"),
        ("The relay operates for two and a half seconds.", "two and a half seconds"),
        ("زمن الفصل نص ثانية.", "نص ثانية"),
        ("زمن الفصل نصف ثانية.", "نصف ثانية"),
        ("زمن الفصل ربع ثانية.", "ربع ثانية"),
    ],
)
def test_fraction_with_unit_is_held_and_masked_without_a_source(text, needle):
    final, segs, verdicts = _run(text)
    assert segs, f"{needle!r} must be held as a numeric segment"
    assert needle not in final, f"an unsourced fraction must not pass: {final!r}"
    assert ct.MASK in final
    assert all(v["masked"] for v in verdicts.values())


def test_half_a_second_is_released_when_a_tool_owns_the_value():
    final, _, verdicts = _run(
        "The relay operates in half a second.",
        tool_results=[{"name": "t", "result": {"operating_time_ms": 500}}],
    )
    assert "half a second" in final
    assert verdicts["1"]["bindings"][0]["value"] == 0.5


def test_two_and_a_half_seconds_binds_only_to_a_2_5_second_source():
    tool = [{"name": "t", "result": {"operating_time_ms": 2500}}]
    assert (
        "two and a half seconds"
        in _run("The relay operates for two and a half seconds.", tool_results=tool)[0]
    )
    assert (
        "two and a half seconds"
        not in _run(
            "The relay operates for two and a half seconds.",
            tool_results=[{"name": "t", "result": {"operating_time_ms": 2000}}],
        )[0]
    )


def test_plain_prose_half_is_not_a_quantity():
    """No unit → ordinary prose must stay untouched (no over-blocking)."""
    text = "Half of the load is fed from bus 1."
    final, segs, _ = _run(text)
    assert not any("Half" in s.text for s in segs)
    assert "Half of the load" in final


# ── item 1: SI suffix letters ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, needle",
    [
        ("The fault current is 1.2k A.", "1.2k A"),
        ("تيار القصر 1.2k أمبير.", "1.2k أمبير"),
        ("The transformer is rated 2M VA.", "2M VA"),
    ],
)
def test_si_suffix_letter_is_held_without_a_source(text, needle):
    # held; in a general explanation an unowned value is shown labelled as general information
    # (owner 2027-01-02) and is masked as soon as the question is about the user's data
    final, segs, verdicts = _run(text)
    assert segs, f"{needle!r} must be held"
    assert needle.rsplit(" ", 1)[0] in final and ct.GENERAL_LABEL in final and ct.MASK not in final
    assert all(not v["masked"] and v["bindings"][0]["label"] == ct.GENERAL_LABEL for v in verdicts.values())
    final2, _, verdicts2 = _run(text, user_texts=["what is the value for my network?"])
    assert ct.MASK in final2 and all(v2["masked"] for v2 in verdicts2.values())


def test_1_2k_A_means_1200_A_and_binds_only_to_a_1200_A_source():
    tool_1200 = [{"name": "t", "result": {"pickup_current_a": 1200.0}}]
    tool_12 = [{"name": "t", "result": {"pickup_current_a": 12.0}}]
    final, _, verdicts = _run("The fault current is 1.2k A.", tool_results=tool_1200)
    assert "1.2k A" in final
    assert verdicts["1"]["bindings"][0]["value"] == 1200.0
    assert "1.2k A" not in _run("The fault current is 1.2k A.", tool_results=tool_12)[0]


def test_unit_symbols_with_their_own_prefix_are_unchanged():
    """'1.2 kA' / '5 m' / '2MVA' keep their existing meaning (no regression)."""
    final, _, verdicts = _run(
        "The fault current is 1.2 kA.",
        tool_results=[{"name": "t", "result": {"pickup_current_a": 1200.0}}],
    )
    assert "1.2 kA" in final
    assert (
        verdicts["1"]["bindings"][0]["value"] == 1.2
        and verdicts["1"]["bindings"][0]["unit"] == "kA"
    )
    final2, segs2, _ = _run("The distance is 5 m.")
    assert any("5 m" in s.text for s in segs2)  # held
    assert "5 m" in final2 and ct.GENERAL_LABEL in final2  # general information in a general explanation


# ── item 1: approximations ────────────────────────────────────────────────────


def test_about_a_dozen_is_held_and_masked_without_a_source():
    final, segs, verdicts = _run("The incident energy is about a dozen cal/cm².")
    assert segs and "dozen" not in final and ct.MASK in final
    assert all(v["masked"] for v in verdicts.values())


def test_a_dozen_means_12_and_binds_only_to_a_12_source():
    tool_12 = [{"name": "arc", "result": {"incident_energy_cal_cm2": 12.0}}]
    final, _, verdicts = _run("The incident energy is about a dozen cal/cm².", tool_results=tool_12)
    assert "dozen" in final
    assert verdicts["1"]["bindings"][0]["value"] == 12.0
    tool_11 = [{"name": "arc", "result": {"incident_energy_cal_cm2": 11.0}}]
    assert (
        "dozen"
        not in _run("The incident energy is about a dozen cal/cm².", tool_results=tool_11)[0]
    )


def test_vague_dozens_is_prose_not_a_quantity():
    final, segs, _ = _run("Dozens of buses were modelled.")
    assert not any("Dozen" in s.text for s in segs)
    assert "Dozens" in final


# ── item 2: the user's own input is shown ─────────────────────────────────────


def test_user_input_restatement_is_shown_including_clearing_time():
    final, _, verdicts = _run("The clearing time is 0.2 s.", user_texts=["clearing time 0.2 s"])
    assert "0.2 s" in final
    assert verdicts["1"]["bindings"][0]["source"] == "user_input"


def test_user_input_in_arabic_releases_the_english_restatement():
    final, _, _ = _run("The clearing time is 0.2 s.", user_texts=["زمن الفصل 0.2 ثانية"])
    assert "0.2 s" in final


def test_a_value_the_user_did_not_give_is_never_shown_as_user_input():
    final, _, verdicts = _run("The clearing time is 0.5 s.", user_texts=["clearing time 0.2 s"])
    assert "0.5" not in final and ct.MASK in final
    assert verdicts["1"]["masked"] is True


def test_user_input_never_releases_a_different_quantity():
    """The user's clearing time must not release an incident energy with the same digits."""
    final, _, verdicts = _run(
        "The incident energy is 0.2 cal/cm².", user_texts=["clearing time 0.2 s"]
    )
    assert "0.2 cal" not in final and verdicts["1"]["masked"] is True


# ── item 2: counts and ordinals are shown ─────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "The study converged in 3 iterations.",
        "توفر ثلاثة محولات في المشروع.",
        "The model has 10 buses and 4 transformers.",
        "يوجد خمسة مولدات وخطوطان.",
    ],
)
def test_counts_are_shown(text):
    final, segs, _ = _run(text)
    assert not segs, f"a count is not an engineering value to withhold: {[s.text for s in segs]}"
    assert final == text


@pytest.mark.parametrize(
    "text", ["المحول 3", "transformer 2 is the loaded one", "المحول رقم 3", "Bus 3"]
)
def test_ordinals_and_equipment_identifiers_are_shown(text):
    final, segs, _ = _run(text)
    assert not segs, [s.text for s in segs]
    assert final == text


def test_a_result_category_is_still_held():
    """A unit-less result (PPE / hazard category) is a computed value, not a count."""
    for text in ("PPE category 4", "hazard category 3"):
        final, segs, verdicts = _run(text)
        assert segs and ct.MASK in final and all(v["masked"] for v in verdicts.values()), text


# ── item 2: normative values come only from the reviewed reference file ──────


def _write_reference(tmp_path: Path, values: list[dict[str, Any]]) -> Path:
    path = tmp_path / "reference_values.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "values": values,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


PPE_CATEGORY = {
    "id": "nfpa70e-ppe-cat-2",
    "value": 2,
    "quantity": "ppe_category",
    "source": "NFPA 70E-2024 Table 130.7(C)(15)",
    "version": "2024",
    "reviewed_by": "engineer-under-test",
    "reviewed_on": "2026-12-31",
}
CTI = {
    "id": "cti-0_2s",
    "value": 0.2,
    "unit": "s",
    "quantity": "arc_duration",
    "source": "IEEE C37.112-2018",
    "version": "2018",
    "clause": "coordination interval",
    "reviewed_by": "engineer-under-test",
    "reviewed_on": "2026-12-31",
}


def test_reviewed_reference_value_is_shown_and_labelled(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [CTI])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    final, _, verdicts = _run("Use a clearing time of 0.2 s for the study.")
    assert "0.2 s" in final
    binding = verdicts["1"]["bindings"][0]
    assert binding["source"] == "reference:cti-0_2s"
    assert binding["label"] == "قيمة مرجعية"
    assert binding["reference"]["source"] and binding["reference"]["version"]
    assert "قيمة مرجعية" in final, "the reader must see that the number is a reference value"


def test_value_absent_from_the_reviewed_file_stays_masked(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [CTI])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    final, _, verdicts = _run("Use a clearing time of 0.3 s for the study.")
    assert "0.3" not in final and ct.MASK in final and verdicts["1"]["masked"] is True


def test_reference_value_with_a_different_unit_stays_masked(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [CTI])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    final, _, verdicts = _run("The incident energy is 0.2 cal/cm².")
    assert "0.2" not in final and verdicts["1"]["masked"] is True


def test_without_the_reviewed_file_nothing_normative_is_shown(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    final, _, verdicts = _run("Use a clearing time of 0.2 s for the study.")
    assert "0.2" not in final and verdicts["1"]["masked"] is True


def test_reference_entries_without_source_or_review_are_rejected(tmp_path, monkeypatch):
    incomplete = dict(CTI)
    del incomplete["reviewed_by"]
    ref = _write_reference(tmp_path, [incomplete])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    with pytest.raises(ValueError):
        ct.load_reference_values()


def test_a_tool_result_outranks_the_reference_file(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [CTI])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    tool = [{"name": "study", "result": {"clearing_time_ms": 200}}]
    _, _, verdicts = _run("The clearing time is 0.2 s.", tool_results=tool)
    assert verdicts["1"]["bindings"][0]["source"].startswith("tool:")


def test_shipped_reference_file_is_valid_and_reviewed():
    """The file that ships with the platform satisfies the review contract."""
    entries = ct.load_reference_values()
    assert isinstance(entries, list)


# ── review round (code-review skill): streaming, variants, strict reference binding ──


def _stream(deltas: list[str], **kw: Any) -> tuple[str, list]:
    f = NumericHoldbackFilter()
    emitted = "".join(f.feed(d) for d in deltas) + f.flush()
    verdicts = verify_numbers(f.segments, **kw)
    return apply_release(emitted, verdicts)[0], f.segments


@pytest.mark.parametrize(
    "deltas, needle",
    [
        (["The relay operates in half", " a", " second", "."], "half a second"),
        (["The relay operates in half a sec", "ond", "."], "half a sec"),
        (["زمن الفصل ", "نصف", " ثانية", "."], "نصف ثانية"),
        (["The incident energy is about a ", "dozen", " cal", "/cm²", "."], "dozen cal"),
        (["It takes two and a half", " seconds", "."], "two and a half seconds"),
        (["A quarter", " of a second", "."], "a quarter of a second"),
        (["The fault current is ", "1.2", "k", " A", "."], "1.2k A"),
        (["The fault current is 1.2e", "3 A", "."], "1.2e3 A"),
    ],
)
def test_fractions_dozen_and_si_are_held_when_the_stream_splits_them(deltas, needle):
    """The filter is fed one provider delta at a time: a fraction word arriving before
    its unit must be carried, not emitted as prose."""
    final, segs = _stream(deltas)
    assert segs, f"{needle!r} split across deltas must still be held"
    # held, then either withheld or shown labelled as general information — never passed silently
    assert ct.MASK in final or ct.GENERAL_LABEL in final, final


@pytest.mark.parametrize(
    "text, needle",
    [
        ("Use a half-second clearing time.", "half-second"),
        ("زمن الفصل نصف-ثانية.", "نصف-ثانية"),
        ("The delay is a third of a second.", "a third of a second"),
        ("The delay is two thirds of a second.", "two thirds of a second"),
        ("زمن الفصل ثلث ثانية.", "ثلث ثانية"),
        ("زمن الفصل ثلثين ثانية.", "ثلثين ثانية"),
        ("زمن الفصل نصفُ ثانية.", "نصفُ ثانية"),
        ("زمن الفصل نصف ثانيةً.", "نصف ثانيةً"),
        ("The delay is ½ s.", "½ s"),
        ("The fault current is 1.2e3 A.", "1.2e3 A"),
        ("The fault current is 1.2K A.", "1.2K A"),
    ],
)
def test_fraction_variants_are_held_without_a_source(text, needle):
    # held; a clearing-time value stays withheld, an unowned value of a general explanation is
    # shown labelled as general information (owner 2027-01-02)
    final, segs, verdicts = _run(text)
    assert segs, f"{needle!r} must be held"
    assert ct.MASK in final or ct.GENERAL_LABEL in final, final
    assert all(v["masked"] or v["bindings"][0]["label"] == ct.GENERAL_LABEL for v in verdicts.values())


def test_thirds_and_scientific_notation_bind_only_to_the_owning_value():
    tool_third = [{"name": "t", "result": {"operating_time_ms": 333}}]
    assert (
        "a third of a second"
        in _run("The delay is a third of a second.", tool_results=tool_third)[0]
    )
    assert (
        "a third of a second"
        not in _run(
            "The delay is a third of a second.",
            tool_results=[{"name": "t", "result": {"operating_time_ms": 500}}],
        )[0]
    )
    assert (
        "two thirds of a second"
        not in _run("The delay is two thirds of a second.", tool_results=tool_third)[0]
    )
    tool_two_thirds = [{"name": "t", "result": {"operating_time_ms": 667}}]
    assert (
        "two thirds of a second"
        in _run("The delay is two thirds of a second.", tool_results=tool_two_thirds)[0]
    )
    assert (
        "1.2e3 A"
        in _run(
            "The fault current is 1.2e3 A.",
            tool_results=[{"name": "t", "result": {"pickup_current_a": 1200.0}}],
        )[0]
    )
    assert (
        "1.2K A"
        in _run(
            "The fault current is 1.2K A.",
            tool_results=[{"name": "t", "result": {"pickup_current_a": 1200.0}}],
        )[0]
    )


def test_counts_cannot_ride_on_the_previous_line_or_a_hyphen():
    """A unit-less RESULT followed by a newline and a count noun stays held; hyphenated and
    singular count nouns are still counts."""
    final, segs, _ = _run("Required PPE category 2\ntransformers: 3")
    assert any("2" in s.text for s in segs) and ct.MASK in final
    for text in ("A 3-bus system", "a three-bus system", "2 transformer units", "3 محول"):
        assert _run(text)[1] == [], text


def test_reference_binding_needs_an_explicit_quantity_and_the_same_unit(tmp_path, monkeypatch):
    """A reviewed reference value is shown only for its own quantity, stated in the text,
    in the same unit — never through unit conversion or without a quantity noun."""
    ref = _write_reference(tmp_path, [CTI])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    assert ct.REFERENCE_LABEL not in _run("It takes 0.2 s.")[0]  # no quantity noun → not a reference value
    assert ct.REFERENCE_LABEL not in _run("The clearing time is 200 ms.")[0]  # same value, other unit → withheld
    assert "200" not in _run("The clearing time is 200 ms.")[0]
    assert "0.2 s" in _run("The clearing time is 0.2 s.")[0]  # the reviewed quantity + unit


def test_unit_less_reference_value_is_labelled(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [PPE_CATEGORY])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    final, _, verdicts = _run("Required PPE category 2.")
    assert "2" in final and "قيمة مرجعية" in final
    assert verdicts["1"]["bindings"][0]["source"] == "reference:nfpa70e-ppe-cat-2"
    assert "3" not in _run("Required PPE category 3.")[0]


def test_a_reviewed_reference_value_of_zero_is_accepted(tmp_path, monkeypatch):
    ref = _write_reference(tmp_path, [dict(PPE_CATEGORY, id="zero", value=0)])
    monkeypatch.setenv("NORMATIVE_REFERENCE_VALUES_FILE", str(ref))
    assert ct.load_reference_values()[0].value == 0.0


def test_equipment_identifier_does_not_release_a_unit_less_decimal():
    """The load 0.5 is a quantity, not an identifier."""
    final, segs, _ = _run("The load 0.5 is unserved.")
    # held as a quantity (not an identifier); unowned in a general explanation → labelled, not passed silently
    assert segs and any("0.5" in s.text for s in segs)
    assert ct.MASK in final or ct.GENERAL_LABEL in final


def test_equipment_nouns_before_a_number_do_not_turn_it_into_a_count():
    """A singular equipment noun in the sentence must not claim the number as a count."""
    final, _, verdicts = _run("The transformer is 1000 kVA.", user_texts=["transformer 1000 kVA"])
    assert "1000 kVA" in final and verdicts["1"]["bindings"][0]["source"] == "user_input"
    final2, _, verdicts2 = _run(
        "The relay operates in half a second.",
        tool_results=[{"name": "t", "result": {"operating_time_ms": 500}}],
    )
    assert "half a second" in final2, verdicts2
