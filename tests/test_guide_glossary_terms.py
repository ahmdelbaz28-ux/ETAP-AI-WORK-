"""tests/test_guide_glossary_terms.py — the Arabic terms of owner item 5 reach the English corpus.

Each Arabic term adds its English term to the search query (never substitutes the question);
an English question is left unchanged.
"""

from __future__ import annotations

import pytest

from etap_user_guide import etap_guide_rag as rag


@pytest.mark.parametrize(
    ("arabic", "english"),
    [
        ("كيف أختار الموتور المناسب؟", "motor"),
        ("ما هو منحنى بدء تشغيل الموتور؟", "motor starting"),
        ("كيف أربط القضيب بالمحوّل؟", "busbar"),
        ("ما هي نقطة التوصيل؟", "connection"),
        ("ما هو طول قضيب التأريض؟", "ground rod"),
    ],
)
def test_the_owner_terms_add_their_english_term(arabic: str, english: str):
    bridged = rag.bridge_query(arabic)
    assert english in bridged.lower()
    assert arabic in bridged  # added, never substituted


def test_every_glossary_entry_is_distinct_and_non_empty():
    keys = [rag.normalize_arabic(arabic) for arabic, _ in rag.AR_EN_GLOSSARY]
    assert len(set(keys)) == len(keys)  # one entry per spelling
    for _arabic, english in rag.AR_EN_GLOSSARY:
        assert english.strip() == english and english


def test_an_english_question_is_unchanged():
    assert rag.bridge_query("How do I size a cable?") == "How do I size a cable?"
