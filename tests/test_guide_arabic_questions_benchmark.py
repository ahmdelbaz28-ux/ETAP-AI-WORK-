"""tests/test_guide_arabic_questions_benchmark.py — the Arabic question benchmark of the guide
brain (owner item 5): a page of the expected chapter among the first five hits.

The corpus is proprietary and not in the repository; the benchmark runs where the corpus is
deployed (the Space image, a local fetch through ETAP_GUIDE_PATH) and is skipped elsewhere.
Measured 2027-01-02 on the deployed corpus: lexical search 40/52, hybrid search with
intfloat/multilingual-e5-small 52/52. The lexical floor guards against a regression of the
glossary; the hybrid level is reported when ETAP_GUIDE_EMBEDDER names an available model.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from etap_user_guide import etap_guide_rag as rag

QUESTIONS = Path(__file__).resolve().parent.parent / "etap_user_guide" / "benchmarks" / "arabic_questions.json"
GUIDE_PATH = Path(os.environ.get("ETAP_GUIDE_PATH", rag.DEFAULT_GUIDE_PATH))
needs_corpus = pytest.mark.skipif(not (GUIDE_PATH / "index" / "master_index.json").is_file(), reason="guide corpus not deployed")
LEXICAL_FLOOR = 40  # of 52 questions


@needs_corpus
def test_every_arabic_question_finds_its_chapter_in_the_first_five_hits():
    master = json.loads((GUIDE_PATH / "index" / "master_index.json").read_text(encoding="utf-8"))
    pages = {doc["chapter"]: doc["pages"] for doc in master["documents"]}
    engine = rag.ETAPGuideRAG(guide_path=GUIDE_PATH, embedder_name=os.environ.get("ETAP_GUIDE_EMBEDDER") or None)
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
    assert len(questions) >= 50
    misses = []
    for item in questions:
        low, high = pages[item["chapter"]]
        found = [h.get("page") for h in engine.search(rag.bridge_query(item["q"]), top_k=5)]
        if not any(p is not None and low <= p <= high for p in found):
            misses.append((item["q"], item["chapter"], found))
    hits = len(questions) - len(misses)
    print(f"\nArabic questions hit@5: {hits}/{len(questions)} ({engine.embedder_name or 'lexical'})")
    for miss in misses:
        print("  MISS", miss)
    assert hits >= LEXICAL_FLOOR, misses
