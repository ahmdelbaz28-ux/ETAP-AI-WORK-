"""tests/test_chat_trust_review3.py — numeric verifier findings of review round 3.

Each test pins one defect reported on PR #797 by the automated review (Greptile) and
confirmed against the code before the fix:
  * signed values escaped the hold-back (``Power is -2.5 MW`` streamed unverified)
  * "PPE level 4" / "PPE category (4)" were read as identifiers and skipped verification
  * a unit separated from its number by a space was discarded whenever a word followed
    ("clearing time 0.5 s at the relay" could never be released)
  * bare ``J`` / ``cal`` were treated as energy *density* (8.3 J released 8.3 J/cm²)
  * a number whose unit arrives in the next delta lost its unit
  * ordinary load-flow result fields (``vm_pu``, ``total_losses_mw``, ``va_degree`` …)
    had no unit, so correct answers about saved results were withheld
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

import api.chat_trust as ct


def _stream(chunks: List[str], tools=(), users=()):
    """Feed ``chunks`` through the hold-back filter and return (released_text, verdicts)."""
    flt = ct.NumericHoldbackFilter()
    emitted = [flt.feed(c) for c in chunks] + [flt.flush()]
    verdicts = ct.verify_numbers(flt.segments, tool_results=list(tools), user_texts=list(users))
    text = "".join(emitted)
    for seg in flt.segments:
        text = text.replace(f"\u27e6n{seg.index}\u27e7", verdicts[str(seg.index)]["text"])
    held = [(s.text, bool(verdicts[str(s.index)]["unverified"])) for s in flt.segments]
    return text, held


def _tool(name: str, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"name": name, "result": result}


# ── signed values ─────────────────────────────────────────────────────────────


def test_negative_values_are_held_and_verified_with_their_sign():
    # before: no segment at all — "-2.5" streamed unverified
    text, held = _stream(["Power is -2.5 MW."])
    assert held == [("-2.5 MW", True)]
    assert text == f"Power is {ct.MASK} MW."

    source = _tool("get_study_results", {"p_mw": -2.5})
    text, held = _stream(["Power is -2.5 MW."], tools=[source])
    assert held == [("-2.5 MW", False)]
    assert text == "Power is -2.5 MW."

    # the sign is part of the value: a +2.5 result never releases "-2.5"
    text, held = _stream(["Power is -2.5 MW."], tools=[_tool("get_study_results", {"p_mw": 2.5})])
    assert held == [("-2.5 MW", True)]

    # the true minus sign and the Arabic digits are held the same way
    assert _stream(["ΔP = −٣ MW."])[1] == [("−٣ MW", True)]


def test_hyphenated_identifiers_are_still_not_numbers():
    # the hyphen of an identifier never turns into a sign
    assert ct._iter_number_matches("MCC-4A and IEC 60909-1 on 2026-12-29") == []


# ── PPE wording ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "answer",
    [
        "Required PPE Category 4 applies.",
        "Required PPE level 4 applies.",
        "Required PPE category (4) applies.",
        "The required PPE level is 2.",
    ],
)
def test_every_ppe_category_wording_is_held_and_needs_the_tool_result(answer):
    # before: "level 4" and "(4)" were read as identifiers → verification status "no_numbers"
    text, held = _stream([answer])
    assert len(held) == 1 and held[0][1] is True, held
    assert "4" not in text.replace(ct.MASK, "") and "2" not in text.replace(ct.MASK, "")

    source = _tool("get_study_results", {"ppe_category": 4})
    text, held = _stream([answer], tools=[source])
    if "level is 2" in answer:
        assert held == [("2", True)]  # category 2 is not in the result → withheld
    else:
        assert held == [(held[0][0], False)]
        assert "4" in text


def test_clause_and_standard_references_are_still_identifiers():
    assert ct._iter_number_matches("per NFPA 70E Table 130.7(C)(15)(a)") == []
    assert ct._iter_number_matches("see IEC 60909 section 4.1.2 and Bus 2") == []
    assert ct._iter_number_matches("Steps:\n1. Open the file\n2) Run the study") == []


# ── units separated from the number ───────────────────────────────────────────


def test_short_units_keep_their_unit_when_an_ordinary_word_follows():
    source = _tool("get_study_results", {"arc_duration_s": 0.5})
    # before: "s" was discarded because "at" follows → unit-less → withheld
    text, held = _stream(["Clearing time 0.5 s at the relay."], tools=[source])
    assert held == [("0.5 s", False)]
    assert text == "Clearing time 0.5 s at the relay."

    # amps written with a capital A before a word are a unit too
    src_a = _tool("get_study_results", {"current_a": 5})
    assert _stream(["The current is 5 A at the bus."], tools=[src_a])[1] == [("5 A", False)]

    # the genuine English words stay non-units: the number is held without a unit
    assert ct._iter_number_matches("There are 5 in the box") == [(10, 11, 11)]
    assert ct._iter_number_matches("about 2 a day") == [(6, 7, 7)]


def test_bare_energy_units_are_not_an_energy_density():
    # before: "J" and "cal" resolved to the energy-density family → 8.3 J released 8.3 J/cm²
    assert ct._canonical_unit("J")[0] == "energy"
    assert ct._canonical_unit("cal")[0] == "energy"
    assert ct._canonical_unit("J/cm²")[0] == "energy_density"

    text, held = _stream(["Incident energy is 8.3 J/cm²."], users=["incident energy 8.3 J"])
    assert held == [("8.3 J/cm²", True)]
    text, held = _stream(["Incident energy is 8.3 cal/cm²."], users=["incident energy 8.3 cal"])
    assert held == [("8.3 cal/cm²", True)]

    # the same unit is still a restatement
    text, held = _stream(["Energy is 830 J."], users=["energy 830 J"])
    assert held == [("830 J", False)]


def test_number_split_from_its_unit_across_deltas_keeps_the_unit():
    source = _tool("get_study_results", {"fault_current_ka": 12.5})
    for chunks in (
        ["Fault current: 12.5 ", "kA."],
        ["Fault current: 12.5", " kA."],
        ["Fault current: 12.5 k", "A."],
    ):
        text, held = _stream(list(chunks), tools=[source])
        assert held == [("12.5 kA", False)], chunks
        assert text == "Fault current: 12.5 kA.", chunks
    # a number that really ends the sentence is not delayed past the end of the stream
    # (owner round 2026-12-31: a count such as "3 buses" is shown, never held)
    assert _stream(["There are 3 ", "buses."])[1] == []


# ── real study results ────────────────────────────────────────────────────────


def _sample_system():
    from core_model.specs import (
        BusSpec,
        GeneratorSpec,
        LineSpec,
        LoadSpec,
        SystemSpec,
        TransformerSpec,
    )
    from services.study_executor import StudyExecutor

    spec = SystemSpec(
        base_mva=100.0,
        buses=[
            BusSpec(
                bus_id=1, voltage_magnitude=1.05, voltage_angle=0.0, bus_type="slack", base_kv=11.0
            ),
            BusSpec(
                bus_id=2, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pq", base_kv=11.0
            ),
            BusSpec(
                bus_id=3, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pq", base_kv=11.0
            ),
        ],
        lines=[
            LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.01, x1=0.05, bshunt1=0.0),
            LineSpec(line_id=2, from_bus_id=2, to_bus_id=3, r1=0.02, x1=0.08, bshunt1=0.0),
        ],
        transformers=[
            TransformerSpec(
                transformer_id=1,
                from_bus_id=1,
                to_bus_id=2,
                r1=0.02,
                x1=0.1,
                tap_ratio=1.0,
                phase_shift_deg=0.0,
            )
        ],
        generators=[
            GeneratorSpec(generator_id=1, bus_id=1, r1=0.01, x1=0.1, internal_voltage_mag=1.05)
        ],
        loads=[LoadSpec(load_id=1, bus_id=3, p_mw=20.0, q_mvar=10.0, constant_impedance=False)],
    )
    return StudyExecutor(cache=None)._build_system_from_spec(spec)


def test_real_load_flow_result_fields_release_saved_values():
    from engine.engine import PowerSystemEngine

    result = PowerSystemEngine(_sample_system()).run_load_flow()
    bus2 = result["bus_voltages"][2]
    answer = (
        f"Bus 2 voltage is {bus2['vm_pu']:.3f} pu at {bus2['va_degree']:.1f} degrees; "
        f"total losses are {result['total_losses_mw']:.3f} MW."
    )
    # before: vm_pu / va_degree / total_losses_mw had no unit in the key lexicon → all withheld
    text, held = _stream([answer], tools=[_tool("get_study_results", result)])
    assert held == [(h[0], False) for h in held], held
    assert text == answer

    # the released text never differs from the saved value beyond the printed precision
    assert (
        f"{bus2['vm_pu']:.2f} pu" not in text or abs(bus2["vm_pu"] - round(bus2["vm_pu"], 2)) < 1e-9
    )
