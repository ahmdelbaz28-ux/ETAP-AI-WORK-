"""tests/test_guide_brain_retrieval.py — the guide brain's retrieval (owner round 4, part B).

Arabic questions over the English guide corpus, the whole retrieved passage inside one context
budget instead of a 400-character cut, hybrid retrieval (BM25 + multilingual embeddings) with a
lexical fallback, and the corpus audit that proves no page of the guide was lost.

The corpus is proprietary and not in the repository: tests that need it run where it is deployed
(the Space image, a local fetch) and are skipped elsewhere; the logic is tested on a small
synthetic corpus in every environment.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from etap_user_guide import etap_guide_rag as rag
from etap_user_guide.audit_guide_corpus import audit_corpus

INDEX = Path(rag.DEFAULT_GUIDE_PATH) / "index"
needs_corpus = pytest.mark.skipif(not (INDEX / "master_index.json").is_file(), reason="guide corpus not deployed")


class _FakeEmbedder:
    """Deterministic embedder for tests: a vector per keyword family (unit length)."""

    FAMILIES = ("load flow", "short circuit", "arc flash", "transformer", "one-line diagram")

    def encode(self, texts: Any, **_kwargs: Any):
        import numpy as np

        if isinstance(texts, str):
            texts = [texts]
        out = []
        for text in texts:
            low = text.lower()
            vector = np.zeros(len(self.FAMILIES), dtype="float32")
            for i, family in enumerate(self.FAMILIES):
                vector[i] = 1.0 if family in low else 0.0
            if not vector.any():
                vector[0] = 1.0
            out.append(vector / np.linalg.norm(vector))
        return np.array(out)


def _corpus(tmp_path: Path, embedder: Any = None) -> rag.ETAPGuideRAG:
    """A small corpus with the real shard format, optionally with a dense index."""
    index = tmp_path / "index"
    (index / "chapters").mkdir(parents=True)
    chunks = [
        "Load Flow Analysis simulates the power system under steady state conditions and reports bus voltages.",
        "Short Circuit Analysis calculates the fault current at a bus using the sequence networks.",
        "Arc Flash Hazard Analysis computes the incident energy and the arc flash boundary per IEEE 1584.",
        "The Transformer Editor edits the transformer impedance, rating and tap settings.",
        "The One-Line Diagram Editor draws buses, branches and inserts elements from the library.",
    ]
    meta = [{"page": 19 + i, "page_end": 19 + i, "page_label": f"1-{i + 1}", "section": None} for i in range(len(chunks))]
    shard = {"chapter": "Chapter 1", "chapter_number": "1", "pages": [19, 23], "chunk_count": len(chunks), "characters": sum(map(len, chunks)), "chunks": chunks, "chunk_meta": meta}
    (index / "chapters" / "ch1.json").write_text(json.dumps(shard), encoding="utf-8")
    master = {
        "format_version": 2,
        "source_document": "ETAP USER GUIDE.PDF",
        "source_md5": "x" * 32,
        "source_pages": 23,
        "total_documents": 1,
        "total_chunks": len(chunks),
        "total_characters": sum(map(len, chunks)),
        "excluded": [{"title": "Table of Contents", "pages": [1, 18], "reason": "front matter"}],
        "documents": [{"chapter": "Chapter 1", "chapter_number": "1", "pages": [19, 23], "chunk_count": len(chunks), "characters": sum(map(len, chunks)), "shard": "chapters/ch1.json"}],
    }
    (index / "master_index.json").write_text(json.dumps(master), encoding="utf-8")
    engine = rag.ETAPGuideRAG(guide_path=tmp_path, embedder_name=None)
    if embedder is not None:
        engine.embedder_name = "test/fake-e5"
        engine.dense = rag.DenseIndex("test/fake-e5", index, embedder=embedder).build(engine.chunks)
    return engine


# ── Arabic questions ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("question", "english"),
    [
        ("كيف أحسب تيار القصر؟", "short circuit"),
        ("ما هو الوميض القوسي؟", "arc flash"),
        ("اشرح تدفق الحمل", "load flow"),
        ("ما هو الومضة القوس؟", "arc flash"),  # different spelling / word order of the glossary key
        ("ما هو القوس الكهربائي وهل يؤثر على الحماية؟", ["arc flash", "protection"]),
        ("كيف أضيف محولاً؟", "transformer"),
    ],
)
def test_an_arabic_question_is_searched_with_english_terms(question: str, english: Any):
    bridged = rag.bridge_query(question)
    expected = english if isinstance(english, list) else [english]
    for term in expected:
        assert term in bridged
    assert question in bridged  # added, never substituted


def test_the_glossary_matches_one_spelling_per_word():
    assert rag.normalize_arabic("القُطْعَةُ أَحْمَد") == "القطعه احمد"
    assert "motor" in rag.bridge_query("مُحَرِّك")  # diacritics do not hide the term
    assert rag.bridge_query("مُحَرِّك") == "مُحَرِّك motor"
    assert rag.bridge_query("طقس") == "طقس"  # no glossary hit: the question unchanged


def test_an_english_question_is_unchanged():
    assert rag.bridge_query("How do I run a load flow?") == "How do I run a load flow?"


def test_an_arabic_question_finds_the_english_passage(tmp_path: Path):
    engine = _corpus(tmp_path)
    hits = engine.search(rag.bridge_query("كيف أحسب تيار القصر؟"), top_k=1)
    assert hits and "Short Circuit" in hits[0]["content"]


def test_chat_retrieval_shares_the_glossary():
    from api import chat_retrieval

    assert chat_retrieval.AR_EN_GLOSSARY is rag.AR_EN_GLOSSARY
    assert chat_retrieval.bridge_query("تيار القصر") == rag.bridge_query("تيار القصر")
    assert chat_retrieval.has_arabic("تيار") and not chat_retrieval.has_arabic("current")


# ── whole passages inside one budget ─────────────────────────────────────────


def test_the_hit_carries_the_whole_passage(tmp_path: Path):
    engine = _corpus(tmp_path)
    hit = engine.search("load flow", top_k=1)[0]
    assert hit["content"] == engine.chunks[0]
    assert hit["retrieval_mode"] == "bm25"
    assert hit["lexical_score"] is not None


@needs_corpus
def test_the_agent_sends_whole_passages_within_the_budget(monkeypatch: pytest.MonkeyPatch):
    from agents import etap_expert_agent as agent

    monkeypatch.setenv("ETAP_GUIDE_CONTEXT_BUDGET", "6000")
    block, provenance = agent._format_guide_block("how do I run a load flow study")
    assert provenance["status"] == "hits"
    assert provenance["context_budget"] == 6000
    assert 0 < provenance["context_chars"] <= 6000
    rows = [line for line in block.splitlines() if line.startswith("  - [")]
    assert 1 <= len(rows) <= 3
    # the first passage is whole: its text is at least as long as the old 400-character cut
    first = rows[0].split("] ", 1)[1]
    assert len(first) > 400
    # a citation with the page of every passage
    assert " p. " in rows[0] or " pp. " in rows[0]


@needs_corpus
def test_the_budget_caps_the_total_and_marks_a_cut(monkeypatch: pytest.MonkeyPatch):
    from agents import etap_expert_agent as agent

    monkeypatch.setenv("ETAP_GUIDE_CONTEXT_BUDGET", "2000")
    block, provenance = agent._format_guide_block("short circuit fault current")
    assert provenance["context_chars"] <= 2000
    rows = [line for line in block.splitlines() if line.startswith("  - [")]
    assert rows and sum(len(r.split("] ", 1)[1]) for r in rows) <= 2000
    assert any(r.rstrip().endswith("…") for r in rows) or len(rows) == 1


def test_a_bad_budget_setting_falls_back(monkeypatch: pytest.MonkeyPatch):
    from agents import etap_expert_agent as agent

    monkeypatch.setenv("ETAP_GUIDE_CONTEXT_BUDGET", "not-a-number")
    assert agent._guide_context_budget() == 6000
    monkeypatch.setenv("ETAP_GUIDE_CONTEXT_BUDGET", "10")
    assert agent._guide_context_budget() == 600  # never below one passage
    monkeypatch.setenv("ETAP_GUIDE_CONTEXT_BUDGET", "999999")
    assert agent._guide_context_budget() == 24000


def test_chat_retrieval_keeps_the_citations_of_whole_passages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from api import chat_retrieval

    engine = _corpus(tmp_path)
    monkeypatch.setattr(agent_module(), "_GUIDE_RAG_SINGLETON", engine)
    monkeypatch.setattr(agent_module(), "_GUIDE_RAG_TRIED", True)
    hits, prov = chat_retrieval._guide_hits("short circuit")
    assert prov["status"] == "hits"
    assert hits[0]["citations"][0]["page"] == 20
    assert "Short Circuit" in hits[0]["text"]


def agent_module():
    from agents import etap_expert_agent

    return etap_expert_agent


# ── hybrid retrieval ──────────────────────────────────────────────────────────


def test_without_an_embedder_the_search_is_lexical(tmp_path: Path):
    engine = _corpus(tmp_path)
    assert engine.embedder_name == ""
    assert engine.retrieval_mode == "bm25"
    assert [h["content"][:9] for h in engine.search("arc flash", top_k=1)] == ["Arc Flash"]


def test_hybrid_search_fuses_both_rankings(tmp_path: Path):
    engine = _corpus(tmp_path, embedder=_FakeEmbedder())
    assert engine.retrieval_mode == "hybrid"
    # the Arabic question has no English word in common with the corpus except through the
    # glossary; the dense half ranks the Arabic text with the English passage directly
    hits = engine.search("كيف أحسب تيار القصر؟", top_k=2)
    assert hits[0]["content"].startswith("Short Circuit")
    assert hits[0]["retrieval_mode"] == "hybrid"


def test_a_dense_only_match_is_found_through_the_fusion(tmp_path: Path):
    engine = _corpus(tmp_path, embedder=_FakeEmbedder())
    # "transformer" is a dense family; the lexical index also has it — remove the lexical
    # signal by searching a question whose only English term is absent from the corpus
    engine._postings = {k: v for k, v in engine._postings.items() if k != "transformer"}
    engine._df = rag.Counter({k: v for k, v in engine._df.items() if k != "transformer"})
    hits = engine.search("transformer editor", top_k=1)
    assert hits and hits[0]["content"].startswith("The Transformer")


def test_the_dense_index_is_cached_and_reused(tmp_path: Path):
    engine = _corpus(tmp_path, embedder=_FakeEmbedder())
    cache = tmp_path / "index" / "embeddings-test-fake-e5.npy"
    assert cache.is_file()
    again = rag.ETAPGuideRAG(guide_path=tmp_path, embedder_name="test/fake-e5")
    again.dense = rag.DenseIndex("test/fake-e5", tmp_path / "index", embedder=AssertionError("must not re-encode")).build(again.chunks)
    assert again.retrieval_mode == "hybrid"


def test_an_embedder_that_cannot_be_loaded_leaves_the_lexical_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = _corpus(tmp_path)
    engine.embedder_name = "model/does-not-exist"

    class _Broken:
        def encode(self, *_a, **_k):
            raise RuntimeError("no model")

    def _no_model(self, chunks):
        raise RuntimeError("no model")

    monkeypatch.setattr(rag.DenseIndex, "build", _no_model)
    assert engine.search("load flow", top_k=1)[0]["content"].startswith("Load Flow")
    assert engine.retrieval_mode == "bm25"
    assert engine._dense_failed is True


def test_the_embedder_is_read_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(rag.DENSE_EMBEDDER_ENV, "intfloat/multilingual-e5-small")
    assert rag.ETAPGuideRAG(guide_path=tmp_path).embedder_name == "intfloat/multilingual-e5-small"
    monkeypatch.setenv(rag.DENSE_EMBEDDER_ENV, "none")
    assert rag.ETAPGuideRAG(guide_path=tmp_path).embedder_name == ""


@needs_corpus
def test_the_real_corpus_answers_an_arabic_question_with_the_right_chapter():
    engine = rag.ETAPGuideRAG()
    hits = engine.search(rag.bridge_query("كيف أدير مكتبة العناصر؟"), top_k=3)
    assert hits
    assert any("ibrary" in h["content"] for h in hits)
    assert all(h["page"] >= 19 for h in hits)


# ── the corpus audit ──────────────────────────────────────────────────────────


def _write_index(tmp_path: Path, *, pages_with_gap: bool = False, wrong_count: bool = False) -> Path:
    index = tmp_path / "idx"
    (index / "chapters").mkdir(parents=True)
    pages = [19, 20, 22, 23] if pages_with_gap else [19, 20, 21, 22]
    chunks = [f"page {p}" for p in pages]
    shard = {"chapter": "C", "pages": [19, 22], "chunk_count": len(chunks), "chunks": chunks, "chunk_meta": [{"page": p, "page_end": p} for p in pages]}
    (index / "chapters" / "c.json").write_text(json.dumps(shard), encoding="utf-8")
    master = {
        "source_document": "ETAP USER GUIDE.PDF", "source_md5": "m" * 32, "source_pages": 22,
        "total_documents": 1, "total_chunks": (99 if wrong_count else len(chunks)), "total_characters": sum(map(len, chunks)),
        "excluded": [{"title": "Table of Contents", "pages": [1, 18]}],
        "documents": [{"chapter": "C", "pages": [19, 22], "chunk_count": len(chunks), "shard": "chapters/c.json"}],
    }
    (index / "master_index.json").write_text(json.dumps(master), encoding="utf-8")
    return index


def test_audit_passes_when_every_page_is_covered(tmp_path: Path):
    report = audit_corpus(_write_index(tmp_path), extraction_summary=None)
    assert report["ok"] is True, report["problems"]
    assert report["pages_covered"] == 4
    assert report["pages_excluded_front_matter"] == list(range(1, 19))
    assert report["pages_missing"] == []


def test_audit_reports_a_page_without_a_chunk(tmp_path: Path):
    report = audit_corpus(_write_index(tmp_path, "pages_with_gap" and True or False) if False else _write_index(tmp_path / "gap", pages_with_gap=True), extraction_summary=None)
    assert report["ok"] is False
    assert 21 in report["pages_missing"]
    assert any("pages 21-21 have no chunk" in p for p in report["problems"])


def test_audit_reports_a_count_mismatch(tmp_path: Path):
    report = audit_corpus(_write_index(tmp_path, wrong_count=True), extraction_summary=None)
    assert report["ok"] is False
    assert any("manifest says 99" in p for p in report["problems"])


def test_audit_on_a_missing_corpus_is_not_ok(tmp_path: Path):
    report = audit_corpus(tmp_path / "nothing", extraction_summary=None)
    assert report["ok"] is False and "not deployed" in report["problems"][0]


@needs_corpus
def test_audit_of_the_deployed_corpus_loses_no_page():
    report = audit_corpus(INDEX)
    assert report["ok"], report["problems"]
    assert report["source_pages"] == 7632
    assert report["pages_covered"] + len(report["pages_excluded_front_matter"]) == 7632
    assert report["pages_missing"] == []
    assert report["chunks"] == 4050
