"""tests/test_chat_general_values.py — general information vs. values that need a tool.

Owner decision (closed beta, 2027-01-02). In a general explanation that computes nothing for
the user's project, a number no source owns is shown labelled «معلومة عامة غير متحققة».
Without a tool, these stay withheld in every explanation: incident energy, clearing times,
PPE, cable sections, relay settings, and any number that would pass for a result of the
user's project (the question is about their project, or a study ran without owning it).
Both directions, Arabic and English.
"""

from __future__ import annotations

from typing import Sequence

from api.chat_trust import (
    GENERAL_LABEL,
    MASK,
    NumericHoldbackFilter,
    summarize_verification,
    verify_numbers,
)

LABEL = f" [{GENERAL_LABEL}]"


def _verdicts(answer: str, user_texts: Sequence[str] = (), tool_results: Sequence = ()) -> dict:
    f = NumericHoldbackFilter()
    f.feed(answer)
    f.flush()
    return verify_numbers(f.segments, tool_results=tool_results, user_texts=list(user_texts))


def _final(answer: str, user_texts: Sequence[str] = (), tool_results: Sequence = ()) -> str:
    f = NumericHoldbackFilter()
    emitted = f.feed(answer) + f.flush()
    verdicts = verify_numbers(f.segments, tool_results=tool_results, user_texts=list(user_texts))
    for index, v in verdicts.items():
        emitted = emitted.replace(f"\u27e6n{index}\u27e7", v["text"])
    return emitted


# ── shown: general explanation, general values ────────────────────────────────


def test_english_general_values_are_shown_with_the_label():
    answer = "The system operates at 50 Hz and 400 V."
    verdicts = _verdicts(answer)
    assert not any(v["masked"] for v in verdicts.values())
    assert _final(answer) == f"The system operates at 50 Hz{LABEL} and 400 V{LABEL}."
    assert all(b["label"] == GENERAL_LABEL and b["kind"] == "general" for v in verdicts.values() for b in v["bindings"])


def test_arabic_general_values_are_shown_with_the_label():
    answer = "يعمل النظام على تردد 50 هرتز وجهد 400 فولت."
    verdicts = _verdicts(answer)
    assert not any(v["masked"] for v in verdicts.values())
    final = _final(answer)
    assert "50 هرتز" in final and "400 فولت" in final and final.count(LABEL) == 2
    assert MASK not in final


def test_a_general_question_in_arabic_gets_general_values_shown():
    answer = "في الشبكات الأوروبية يكون الجهد الاسمي 400 فولت والتردد 50 هرتز."
    final = _final(answer, user_texts=["ما الجهد القياسي في أوروبا؟"])
    assert MASK not in final and final.count(LABEL) == 2


def test_a_general_question_in_english_gets_general_values_shown():
    answer = "European distribution networks use 400 V at 50 Hz."
    final = _final(answer, user_texts=["What is the standard voltage in Europe?"])
    assert MASK not in final and final.count(LABEL) == 2


# ── withheld: the values that need a tool, in a general explanation too ────────


def test_incident_energy_is_withheld_without_a_tool():
    answer = "Typical incident energy values are 8.3 cal/cm² at the bus."
    final = _final(answer, user_texts=["Explain arc flash."])
    assert "8.3" not in final and MASK in final


def test_incident_energy_in_arabic_is_withheld_without_a_tool():
    answer = "تبلغ طاقة الوميض 8.3 جول/سم² عند القاطع."
    final = _final(answer, user_texts=["اشرح الوميض القوسي."])
    assert "8.3" not in final and MASK in final


def test_clearing_time_is_withheld_without_a_tool():
    final = _final("The clearing time is 0.2 s for this breaker.", user_texts=["Explain protection."])
    assert "0.2" not in final and MASK in final


def test_clearing_time_in_cycles_and_in_arabic_is_withheld():
    assert MASK in _final("The relay clears in 5 cycles.", user_texts=["Explain protection."])
    assert "0.5" not in _final("زمن الفصل 0.5 ثانية.", user_texts=["اشرح الحماية."])


def test_ppe_category_is_withheld_without_a_tool():
    assert MASK in _final("Use Category 2 PPE for this task.", user_texts=["What is PPE?"])
    assert MASK in _final("معدات الوقاية المطلوبة فئة 2.", user_texts=["ما هي معدات الوقاية؟"])


def test_cable_section_is_withheld_without_a_tool():
    assert MASK in _final("A 95 mm² cable is typical.", user_texts=["Explain cables."])
    assert MASK in _final("The cable size is 4/0 AWG.", user_texts=["Explain cables."])
    assert MASK in _final("مقطع الكابل 95 مم².", user_texts=["اشرح الكابلات."])


def test_relay_settings_are_withheld_without_a_tool():
    assert MASK in _final("Set the pickup to 400 A and the time dial to 0.3.", user_texts=["Explain relays."])
    assert MASK in _final("ضبط المرحل 400 أمبير.", user_texts=["اشرح المرحلات."])


def test_working_distance_and_boundary_stay_withheld_without_a_tool():
    assert MASK in _final("At a working distance of 455 mm the boundary is 1.2 m.", user_texts=["Explain arc flash."])


# ── withheld: anything that would pass for a result of the user's project ──────


def test_a_question_about_the_users_project_keeps_unowned_numbers_withheld():
    answer = "The fault current is 12.5 kA and your voltage is 11 kV."
    verdicts = _verdicts(answer, user_texts=["My voltage is 11 kV. What is the fault current?"])
    # 12.5 kA is owned by nothing → withheld; 11 kV is the user's own restatement (not general information)
    assert verdicts["1"]["masked"] is True
    assert verdicts["2"]["masked"] is False
    assert all(b.get("label") != GENERAL_LABEL for b in verdicts["2"]["bindings"])
    assert MASK in _final("The fault current is 12.5 kA.", user_texts=["my network has 11 kV"])


def test_a_question_about_the_users_project_in_arabic_keeps_numbers_withheld():
    answer = "تيار القصر في مشروعك 12.5 كيلوأمبير."
    assert "12.5" not in _final(answer, user_texts=["ما تيار القصر في مشروعي؟"])


def test_an_input_value_in_the_question_keeps_unowned_numbers_withheld():
    assert MASK in _final("The fault current is 12.5 kA.", user_texts=["voltage 11 kV, fault current?"])


def test_a_tool_result_in_the_request_keeps_unowned_numbers_withheld():
    tool = {"name": "run_study", "result": {"voltage_kv": 11.0}}
    answer = "The voltage is 11 kV and the frequency is 50 Hz."
    verdicts = _verdicts(answer, user_texts=["run the study"], tool_results=[tool])
    # the tool owns 11 kV; 50 Hz is owned by nothing and, with a study result present, is withheld
    assert verdicts["2"]["masked"] is True


# ── the summary ───────────────────────────────────────────────────────────────


def test_the_summary_counts_general_values():
    s = summarize_verification(_verdicts("The system operates at 50 Hz and 400 V."), verifier_error=False)
    assert s["general"] == 2 and s["masked"] == 0 and s["status"] == "verified"
    s = summarize_verification(_verdicts("Incident energy 8.3 cal/cm².", user_texts=["Explain arc flash."]), verifier_error=False)
    assert s["general"] == 0 and s["masked"] == 1
