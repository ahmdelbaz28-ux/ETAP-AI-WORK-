"""tests/test_guide_wiring_22.py — 2.2 ETAP Guide grounding contracts.

Launch remediation 2.2 (verified: the corpus is real but unreachable —
gitignored artifacts, no Dockerfile copy, ZERO production callers, an
impossible sandbox-import instruction in the prompt, hardcoded manual count).

Contracts:
1. Corpus NOT deployed (forced): the expert agent answers from the frozen
   KB and appends the VISIBLE fallback note — never implying the guide was
   consulted. Provenance reports corpus_not_deployed + chunks_loaded=0.
   (Hermetic: a developer who built the corpus locally must still exercise this path.)
2. Corpus deployed (fixture chunks): retrieval returns cited guide content
   ABOVE the KB block.
3. /health reports etap_guide_chunks_loaded computed from ACTUAL files (0 when
   the index is absent) and etap_manuals from the extraction summary (35) — not hardcoded.
4. The prompt no longer instructs an impossible sandbox import.
"""

from __future__ import annotations

import json
from pathlib import Path

import agents.etap_expert_agent as exa
from agents.etap_expert_agent import ETAPExpertAgent, _format_guide_block

REPO = Path(__file__).resolve().parent.parent


def test_corpus_absent_produces_visible_fallback_and_honest_provenance(monkeypatch):
    """With NO deployed corpus the fallback must be explicit (gitignored index → not in git)."""
    # Force the "nothing deployed" state regardless of a locally built index/.
    monkeypatch.setattr(exa, "_GUIDE_RAG_SINGLETON", None)
    monkeypatch.setattr(exa, "_GUIDE_RAG_TRIED", True)
    block, prov = _format_guide_block("How do I run a load flow in ETAP?")
    assert block == ""
    assert prov["status"] == "corpus_not_deployed"
    assert prov["chunks_loaded"] == 0

    agent = ETAPExpertAgent()
    result = agent.answer("How do I run a load flow study in ETAP?")
    assert result["guide_retrieval"]["status"] == "corpus_not_deployed"
    assert "ETAP Guide corpus not deployed" in result["response"]
    assert "skills/etap-expert.md" in result["response"]  # names the actual source


def test_corpus_deployed_returns_cited_hits_above_kb(tmp_path, monkeypatch):
    """Fixture corpus: the guide layer returns cited content (guide ABOVE KB)."""
    import agents.etap_expert_agent as exa

    class _FakeRAG:
        chunks = ["chunk-1", "chunk-2"]

        def search(self, query, top_k=5):
            return [
                {
                    "chapter": "Ch. 15 Short-Circuit",
                    "page": 431,
                    "content": "Run the short-circuit study from the Study Case toolbar.",
                }
            ]

    monkeypatch.setattr(exa, "_GUIDE_RAG_SINGLETON", _FakeRAG())
    monkeypatch.setattr(exa, "_GUIDE_RAG_TRIED", True)

    block, prov = _format_guide_block("short circuit procedure")
    assert prov["status"] == "hits"
    assert prov["chunks_loaded"] == 2
    assert "Ch. 15 Short-Circuit" in block and "p. 431" in block

    agent = ETAPExpertAgent()
    result = agent.answer("short circuit procedure")
    assert result["guide_retrieval"]["status"] == "hits"
    # Guide cited content appears in the delivered answer
    assert "Ch. 15 Short-Circuit" in result["response"]
    assert "ETAP Guide corpus not deployed" not in result["response"]


def test_health_reports_real_computed_counts(tmp_path):
    import api.shared_handlers as sh

    # Ground truth from extraction_summary.json: 35 successfully extracted.
    summary = json.loads((REPO / "etap_user_guide" / "extraction_summary.json").read_text())
    assert sh.ETAP_MANUAL_COUNT == summary["successful"] == 35
    # The module constant always equals what the ACTUAL files on disk yield (0 in a
    # fresh clone — index/ is gitignored; >0 only where the corpus was fetched/built).
    assert sh._compute_etap_guide_counts()[1] == sh.ETAP_GUIDE_CHUNKS_LOADED
    health = sh.build_health_response()
    assert health["etap_guide_chunks_loaded"] == sh.ETAP_GUIDE_CHUNKS_LOADED
    assert health["etap_manuals"] == 35
    # Hermetic absent case: an empty guide directory reports chunks_loaded = 0, never a guess.
    assert sh._compute_etap_guide_counts(tmp_path) == (0, 0)


def test_prompt_no_longer_instructs_impossible_sandbox_import():
    src = (REPO / "prompts" / "etap_engineer_agent_v2.yaml").read_text()
    assert "Python API: from etap_user_guide.etap_guide_rag import ETAPGuideRAG" not in src, (
        "the prompt must not instruct a sandbox import that ALLOWED_IMPORT_NAMES forbids"
    )
    assert "Direct File Access: etap_user_guide/extracted" not in src
    # The corrected ground-truth claim is present
    assert "2,515 pages" in src
