"""
agents/etap_expert_agent.py — ETAP Expert Skill Agent

Implements the ETAP Expert skill as a runtime-active agent that:
  1. Loads its knowledge base from skills/etap-expert.md (4,400+ lines)
  2. Classifies each user question via rule-based pattern matching into
     one of four modes: COMPLETE / INCOMPLETE / WRONG / ADMS
  3. Runs an internal simulation when applicable (cable sizing, transformer
     sizing, arc flash, relay coordination, FLISR, etc.)
  4. Formats the response using the mandatory Format A/B/C/D templates
     defined by the skill

C6 REFACTOR: The classification patterns, simulation engine, and
response formatters have been extracted into the
``agents.etap_expert`` sub-package (classifier.py, simulator.py,
formatter.py). This file is now a thin orchestrator that imports
from those sub-modules. All public functions are re-exported from
the package for backward compatibility:

    from agents.etap_expert import classify, simulate_cable_sizing

Registered as study_type="etap_expert" in api/studies.py and callable
via POST /api/v1/studies/run.

References:
  - skills/etap-expert.md            (knowledge base)
  - skills/etap-ai-agent-system-prompt.md  (system prompt)
  - prompts/etap_expert_agent.prompt.yaml  (LLM prompt for Mastra side)
  - api/studies.py:_run_native_study       (dispatch entry point)
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from agents.etap_expert.classifier import (
    classify,
    find_incomplete_pattern,
    find_wrong_pattern,
)
from agents.etap_expert.formatter import (
    format_adms,
    format_complete,
    format_incomplete,
    format_wrong,
)
from agents.etap_expert.simulator import (
    generic_complete_response,
    try_cable_sizing_simulation,
)
from agents.orchestrator import AgentResult, AgentStatus, BaseAgent, EngineeringTask, StudyType

logger = logging.getLogger("agent.etap_expert")

# ---------------------------------------------------------------------------
# Skill knowledge loader — single source of truth, loaded once
# ---------------------------------------------------------------------------

_SKILL_PATH = Path(__file__).resolve().parent.parent / "skills" / "etap-expert.md"
_SYSTEM_PROMPT_PATH = (
    Path(__file__).resolve().parent.parent / "skills" / "etap-ai-agent-system-prompt.md"
)

_skill_cache: str | None = None
_system_prompt_cache: str | None = None


def _load_skill() -> str:
    """Load the skill knowledge base (cached after first call)."""
    global _skill_cache
    if _skill_cache is None:
        if not _SKILL_PATH.exists():
            logger.warning("Skill knowledge file missing: %s", _SKILL_PATH)
            _skill_cache = ""
        else:
            _skill_cache = _SKILL_PATH.read_text(encoding="utf-8")
            logger.info("ETAP Expert skill loaded: %d chars", len(_skill_cache))
    return _skill_cache


# ---------------------------------------------------------------------------
# Deterministic KB retrieval (R5 finding F-EE-1 remediation)
# ---------------------------------------------------------------------------

# Question tokens that carry no retrieval signal.
_RETRIEVAL_STOPWORDS = {
    "what", "which", "when", "where", "does", "are", "the", "and", "for",
    "with", "how", "can", "should", "have", "has", "was", "were", "into",
    "from", "that", "this", "there", "their", "about", "please", "tell",
}

# Small curated related-term expansion so configuration/capability questions
# also surface the KB content that uses related vocabulary (e.g. winding
# connection configurations -> the KB's Star-Delta connection content).
# Strong terms are content-bearing equipment semantics and outrank the
# weak structural terms in retrieval ranking.
_RELATED_TERMS: dict[str, tuple[str, ...]] = {
    "winding": ("star-delta", "delta", "wye", "2-winding", "3-winding"),
    "connection": ("star-delta", "delta", "wye", "vector group"),
    "configuration": ("parameter", "setting", "model"),
    "supported": ("available", "element", "study type", "capability"),
    "transformer": ("inrush", "impedance", "tap", "mva", "%z", "xfmr"),
}
# Content-bearing related terms (weight 1.0); all others score 0.25.
_RELATED_STRONG = {
    "star-delta", "delta", "wye", "2-winding", "3-winding", "vector group",
    "inrush", "impedance",
}


def _token_matches(token: str, line_lower: str) -> bool:
    """Substring match with naive singular/plural tolerance."""
    return token in line_lower or (token.endswith("s") and token[:-1] in line_lower)


def _nearest_section_heading(lines: list[str], idx: int) -> str:
    """Nearest markdown heading above the given line (for provenance labels)."""
    for j in range(idx, -1, -1):
        stripped = lines[j].strip()
        if stripped.startswith("#"):
            return stripped.lstrip("# ").strip()
    return "knowledge base"


def retrieve_kb_passages(question: str, max_passages: int = 6) -> list[dict[str, str]]:
    """Deterministic keyword retrieval over the frozen KB (skills/etap-expert.md).

    Scores every KB line by question-token overlap (weight 1.0) plus curated
    related-term overlap (weight 0.5); returns the top token-scored passages
    and the top related-term passages, each labeled with its nearest KB
    section heading. Pure substring scoring — no randomness, no network, no
    LLM (deterministic per the frozen no-LLM-judge policy).
    """
    skill = _load_skill()
    if not skill:
        return []
    raw_tokens = [
        t
        for t in re.findall(r"[a-z0-9%]+", question.lower())
        if len(t) >= 4 and t not in _RETRIEVAL_STOPWORDS
    ]
    if not raw_tokens:
        return []
    # Deduplicate tokens preserving order; also key the related-term lookup
    # by the singular form so plurals hit the map.
    tokens: list[str] = []
    for t in raw_tokens:
        if t not in tokens:
            tokens.append(t)
    related: list[str] = []
    for t in tokens:
        key = t[:-1] if t.endswith("s") and t[:-1] in _RELATED_TERMS else t
        for rel in _RELATED_TERMS.get(key, ()):
            if rel not in related:
                related.append(rel)

    lines = skill.splitlines()
    token_hits: list[tuple[float, int, str]] = []
    # Per-strong-term best representative: guarantees semantic diversity so a
    # vocabulary-dense line (e.g. an impedance table) cannot crowd out the
    # line that actually carries another term (e.g. the Star-Delta row).
    term_best: dict[str, tuple[float, int, str]] = {}
    weak_hits: list[tuple[float, int, str]] = []
    related_sorted = sorted(related, key=len, reverse=True)
    for idx, line in enumerate(lines):
        low = line.lower().strip()
        if len(low) < 8:
            continue
        t_score = 0.0
        for t in tokens:
            if _token_matches(t, low):
                t_score += 1.0
        if t_score > 0:
            token_hits.append((t_score, idx, line.rstrip()))
        matched_strong: list[str] = []
        weak_score = 0.0
        for rel in related_sorted:
            if rel in low and not any(rel in m or m in rel for m in matched_strong):
                if rel in _RELATED_STRONG:
                    matched_strong.append(rel)
                else:
                    weak_score += 0.25
        for rel in matched_strong:
            cand = (1.0 + weak_score, idx, line.rstrip())
            if rel not in term_best or (cand[0] > term_best[rel][0]) or (
                cand[0] == term_best[rel][0] and cand[1] < term_best[rel][1]
            ):
                term_best[rel] = cand
        if not matched_strong and weak_score > 0:
            weak_hits.append((weak_score, idx, line.rstrip()))

    token_hits.sort(key=lambda x: (-x[0], x[1]))
    term_reps = sorted(term_best.items(), key=lambda kv: (-kv[1][0], kv[0]))
    weak_hits.sort(key=lambda x: (-x[0], x[1]))

    picked: list[tuple[int, str]] = []
    seen: set[int] = set()
    n_token = max_passages - 2 if (term_reps and max_passages >= 3) else max_passages
    for _s, idx, line in token_hits[: max(n_token, 0)]:
        if idx not in seen:
            picked.append((idx, line))
            seen.add(idx)
    for _term, (s, idx, line) in term_reps:
        if len(picked) >= max_passages:
            break
        if idx not in seen:
            picked.append((idx, line))
            seen.add(idx)
    for _s, idx, line in weak_hits:
        if len(picked) >= max_passages:
            break
        if idx not in seen:
            picked.append((idx, line))
            seen.add(idx)

    picked.sort(key=lambda x: x[0])
    passages = [
        {
            "heading": _nearest_section_heading(lines, idx),
            "line": line.strip(),
            "kb_line": idx + 1,
        }
        for idx, line in picked
    ]
    return passages


def _format_guide_block(question: str) -> tuple[str, dict[str, Any]]:
    """Attempt ETAP Guide retrieval — the AUTHORITATIVE layer above the frozen KB.

    Launch remediation 2.2: the guide corpus IS real (37 PDFs extracted, 2,515
    pages — etap_user_guide/extraction_summary.json) but was unreachable at
    runtime (chunks/index gitignored; Dockerfile never copied them; the RAG
    engine had ZERO production callers). This wiring makes the attempt, and —
    critically — makes its unavailability VISIBLE: when the corpus is not
    deployed the caller appends the explicit fallback note instead of implying
    the guide was consulted.

    H6 (2026-12-30): the corpus is now deployed — the official ETAP User Guide
    as format-v2 chapter shards fetched into the image at Docker build time from
    a private HF dataset (etap_user_guide/fetch_corpus.py). Hits carry
    ``chapter``/``page``/``content`` so the block cites chapter + page for real.

    Returns (block_text_or_empty, provenance dict). Never raises.
    """
    global _GUIDE_RAG_SINGLETON, _GUIDE_RAG_TRIED
    provenance: dict[str, Any] = {"status": "unavailable", "chunks_loaded": 0}
    try:
        if not _GUIDE_RAG_TRIED:
            _GUIDE_RAG_TRIED = True
            try:
                from etap_user_guide.etap_guide_rag import ETAPGuideRAG  # noqa: PLC0415

                _GUIDE_RAG_SINGLETON = ETAPGuideRAG()
            except Exception as import_exc:  # corpus module or data missing
                logger.info("ETAP Guide RAG unavailable: %s", import_exc)
                _GUIDE_RAG_SINGLETON = None
        rag = _GUIDE_RAG_SINGLETON
        if rag is None or not getattr(rag, "chunks", []):
            provenance["status"] = "corpus_not_deployed"
            return "", provenance
        provenance["chunks_loaded"] = len(rag.chunks)
        hits = rag.search(question, top_k=3)
        if not hits:
            provenance["status"] = "no_hits"
            return "", provenance
        # Owner round 4 (guide brain): the whole retrieved passage, not a 400-character cut.
        # The passages are fitted into one context budget; the first passage is always sent in
        # full, the following ones while the budget lasts (a cut passage ends with "…").
        budget = _guide_context_budget()
        remaining = budget
        rows = []
        for position, h in enumerate(hits[:3]):
            cite = h.get("chapter") or h.get("doc_title") or h.get("source") or "ETAP User Guide"
            page = h.get("page") or h.get("page_num") or ""
            pages = f"pp. {h['page']}-{h['page_end']}" if h.get("page_end") and h.get("page_end") != h.get("page") else (
                f"p. {page}" if page else ""
            )
            passage = " ".join(str(h.get("content") or h.get("text") or "").split())
            if position > 0 and remaining <= 200:
                break
            if len(passage) > remaining:
                passage = passage[: max(remaining - 2, 0)].rstrip() + " …"
            rows.append(f"  - [{cite}{(' ' + pages) if pages else ''}] {passage}")
            remaining -= len(passage)
        provenance["status"] = "hits"
        provenance["hits"] = len(rows)
        provenance["context_chars"] = budget - max(remaining, 0)
        provenance["context_budget"] = budget
        provenance["retrieval_mode"] = hits[0].get("retrieval_mode")
        block = (
            "ETAP User Guide (authoritative, etap_user_guide corpus):\n"
            + "\n".join(rows)
        )
        return block, provenance
    except Exception as exc:  # noqa: BLE001 — guide is additive; never break the answer
        provenance["status"] = "unavailable"
        provenance["error"] = str(exc)[:150]
        return "", provenance


_GUIDE_RAG_SINGLETON = None
_GUIDE_RAG_TRIED = False


def _guide_context_budget() -> int:
    """Characters of retrieved guide text sent to the model (``ETAP_GUIDE_CONTEXT_BUDGET``)."""
    import os  # noqa: PLC0415

    try:
        value = int(os.environ.get("ETAP_GUIDE_CONTEXT_BUDGET", "") or 6000)
    except ValueError:
        value = 6000
    return max(600, min(value, 24000))


def _format_kb_block(question: str) -> str:
    """Render retrieved KB passages as a provenance-labeled excerpt block."""
    passages = retrieve_kb_passages(question)
    if not passages:
        return ""
    rows = [
        f"  - [{p['heading']} | skills/etap-expert.md line {p['kb_line']}] {p['line']}"
        for p in passages
    ]
    return "KB-retrieved canonical content (skills/etap-expert.md):\n" + "\n".join(rows)


def _load_system_prompt() -> str:
    """Load the skill system prompt (cached)."""
    global _system_prompt_cache
    if _system_prompt_cache is None:
        if not _SYSTEM_PROMPT_PATH.exists():
            _system_prompt_cache = ""
        else:
            _system_prompt_cache = _SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    return _system_prompt_cache


# ---------------------------------------------------------------------------
# Backward-compat aliases for the old private functions (tests may call these).
# ---------------------------------------------------------------------------


def _try_cable_sizing_simulation(question: str) -> dict[str, Any] | None:
    return try_cable_sizing_simulation(question)


def _generic_complete_response(question: str) -> dict[str, Any]:
    return generic_complete_response(question)


def _format_a_complete(question: str, simulation: dict[str, Any]) -> str:
    return format_complete(question, simulation)


def _format_b_incomplete(question: str, missing: str, clarifying_q: str) -> str:
    return format_incomplete(question, missing, clarifying_q)


def _format_c_wrong(question: str, problem: str, correct: str) -> str:
    return format_wrong(question, problem, correct)


def _format_d_adms(question: str) -> str:
    return format_adms(question)


# ---------------------------------------------------------------------------
# Agent class
# ---------------------------------------------------------------------------


class ETAPExpertAgent(BaseAgent):
    """ETAP Expert Agent — implements the 6-step workflow with Format A/B/C/D.

    Registered as study_type="etap_expert" in api/studies.py.
    Loads its knowledge base from skills/etap-expert.md.

    Classification, simulation, and formatting are delegated to the
    ``agents.etap_expert`` sub-package modules.
    """

    prompt_handle = "etap_expert_agent"

    def __init__(self) -> None:
        super().__init__("etap_expert")
        skill_text = _load_skill()
        if not skill_text:
            logger.warning(
                "ETAP Expert skill knowledge base is empty — agent will operate in degraded mode",
            )
        _load_system_prompt()

    # ----- Public API -----

    def answer(self, question: str) -> dict[str, Any]:
        """Answer a question using the 6-step workflow.

        Returns a dict with keys: classification, response (Format A/B/C/D text),
        skill_loaded (bool), skill_chars (int), guide_retrieval (provenance).
        """
        cls = classify(question)

        guide_block, guide_prov = _format_guide_block(question)

        if cls == "adms":
            response = format_adms(question)
        elif cls == "wrong":
            problem, correct = find_wrong_pattern(question)
            response = format_wrong(question, problem, correct)
        elif cls == "incomplete":
            missing, clarifying = find_incomplete_pattern(question)
            response = format_incomplete(question, missing, clarifying)
        else:  # complete
            sim = try_cable_sizing_simulation(question) or generic_complete_response(question)
            response = format_complete(question, sim)
            # R5 finding F-EE-1 remediation: route configuration/capability
            # questions through the KB retrieval path so canonical KB content
            # (not a generic template) reaches the response.
            kb_block = _format_kb_block(question)
            if kb_block:
                response = response + "\n\n" + kb_block

        # Launch remediation 2.2: the ETAP Guide corpus is the AUTHORITATIVE
        # layer and is attempted BEFORE everything else — when deployed and
        # hitting, its cited content goes ABOVE the answer. The frozen KB is
        # never weakened (it remains the working grounding underneath).
        if guide_block:
            response = guide_block + "\n\n" + response
        elif guide_prov.get("status") == "corpus_not_deployed":
            # Visible fallback (2.2): never imply the guide was consulted
            # when it is not deployed.
            response = (
                response
                + "\n\n[ETAP Guide corpus not deployed — answering from the frozen "
                "KB (skills/etap-expert.md); the image must fetch the private guide corpus "
                "at build time (etap_user_guide/fetch_corpus.py) to enable authoritative "
                "guide retrieval with citations.]"
            )

        return {
            "classification": cls,
            "format": {"complete": "A", "incomplete": "B", "wrong": "C", "adms": "D"}[cls],
            "response": response,
            "skill_loaded": bool(_load_skill()),
            "skill_chars": len(_load_skill()),
            "workflow_steps_executed": 6,
            "guide_retrieval": guide_prov,
        }

    async def execute(self, task: EngineeringTask) -> AgentResult:
        """Async wrapper for orchestrator compatibility."""
        question = str(task.parameters.get("question", "")).strip()
        if not question:
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.LOAD_FLOW,
                status=AgentStatus.FAILED,
                data={},
                validation_errors=["Missing 'question' parameter"],
            )
        try:
            data = self.answer(question)
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.LOAD_FLOW,
                status=AgentStatus.COMPLETED,
                data=data,
            )
        except Exception as exc:
            logger.exception("ETAPExpertAgent failed")
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.LOAD_FLOW,
                status=AgentStatus.FAILED,
                data={},
                validation_errors=[str(exc)],
            )

    # ----- Backward-compat helper methods -----

    @staticmethod
    def _find_wrong_pattern(question: str) -> tuple[str, str]:
        return find_wrong_pattern(question)

    @staticmethod
    def _find_incomplete_pattern(question: str) -> tuple[str, str]:
        return find_incomplete_pattern(question)

    def get_agent_info(self) -> dict[str, Any]:
        return {
            "name": self.agent_name,
            "prompt_handle": self.prompt_handle,
            "skill_loaded": bool(_load_skill()),
            "skill_chars": len(_load_skill()),
            "knowledge_base": "skills/etap-expert.md",
            "study_type": "etap_expert",
            "supported_formats": ["A (complete)", "B (incomplete)", "C (wrong)", "D (ADMS)"],
        }


# ---------------------------------------------------------------------------
# Module-level convenience — allows `python -m agents.etap_expert_agent` smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) < 2:
        print("Usage: python -m agents.etap_expert_agent 'your ETAP question'")
        sys.exit(1)

    agent = ETAPExpertAgent()
    result = agent.answer(" ".join(sys.argv[1:]))
    print(json.dumps(result, indent=2, ensure_ascii=False))
