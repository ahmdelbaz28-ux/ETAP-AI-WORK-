"""Unit tests for deterministic Arabic/bilingual normalization (VG-01)."""

from __future__ import annotations

import pytest

from engine.arabic_text import contains_phrase, is_negated_utterance, normalize_arabic

PARITY_CASES: list[tuple[str, str]] = [
    ("تَدَفُّقُ الحِمْلِ", "تدفق الحمل"),
    ("إيقافُ الطَّوَارِئ", "ايقاف الطوارئ"),
    ("سـريـان الـحـمل", "سريان الحمل"),
    ("قصر الدائرة", "قصر الدائره"),
    ("أحاديُّ الخَطِّ", "احادي الخط"),
    ("إعـداد مـحـرك ١١ ك.ف", "اعداد محرك 11 ك ف"),
    ("فحص جهد باص ٠٤", "فحص جهد باص 04"),
    ("شورت سركت على باص ٣٣، و ١١", "شورت سركت علي باص 33 و 11"),
    ("آلة وَإِلَىٰ أَعْلَى", "اله والي اعلي"),
    ("Run LOAD_FLOW / Fault-Study!", "run load flow fault study"),
    ("arc-flash 495mm — محطة ١", "arc flash 495mm محطه 1"),
    ("لاَ تُوَقِّفُ التَّشْغِيلَ؟", "لا توقف التشغيل"),
    ("تنسيق الوقاية والريليهات", "تنسيق الوقايه والريليهات"),
    ("   شغّل   الـلود   فلو   ", "شغل اللود فلو"),
    ("وميض القوس الكهربائي", "وميض القوس الكهربائي"),
    ("دراسة التوافقيات ٢٠٢٦", "دراسه التوافقيات 2026"),
    ("هَبُوط الجهد بالـ Feeder 2", "هبوط الجهد بال feeder 2"),
    ("تصدير PDF؛ ثم DXF", "تصدير pdf ثم dxf"),
]


@pytest.mark.parametrize(("raw", "expected"), PARITY_CASES)
def test_normalize_arabic_edge_cases(raw: str, expected: str) -> None:
    assert normalize_arabic(raw) == expected


def test_contains_phrase_enforces_word_boundaries() -> None:
    norm = normalize_arabic("inspect the asphalt substation yard")
    assert contains_phrase(norm, "fault") is False

    norm_ar = normalize_arabic("شغّل اللود فلو والوقايه على الباص")
    assert contains_phrase(norm_ar, "اللود فلو") is True
    assert contains_phrase(norm_ar, "وقايه") is True


def test_is_negated_utterance_detects_arabic_and_english_negation() -> None:
    assert is_negated_utterance(normalize_arabic("ما نبي نسوي شورت سيركت")) is True
    assert is_negated_utterance(normalize_arabic("لا تشغل سريان الحمل الحين")) is True
    assert is_negated_utterance(normalize_arabic("don't run load flow now")) is True
    assert is_negated_utterance(normalize_arabic("احسب سريان الحمل للشبكة")) is False
