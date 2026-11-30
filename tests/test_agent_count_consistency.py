"""Consistency gate ensuring code and docs reconcile 27/30/25 agent counts cleanly."""

from __future__ import annotations

import re
from pathlib import Path

from agents.registry import (
    AGENT_KEY_ALIASES,
    CANONICAL_AGENT_KEYS,
    all_registered_keys,
)
from api.shared_handlers import AGENT_COUNT, AGENTS

ROOT = Path(__file__).resolve().parent.parent

CANONICAL_DISCLOSURE = (
    "27 canonical specialist agents "
    "(30 registered keys incl. 3 backward-compat aliases; 25 in the public AGENTS catalog)"
)

SURFACES = [
    ROOT / "README.md",
    ROOT / "README.hf.md",
    ROOT / "AGENTS.md",
    ROOT / "hf-space" / "README.md",
    ROOT / "skills" / "ahmed-etap" / "SKILL.md",
]

ACTIVE_ARCHITECTURE_DOCS = [
    ROOT / "docs" / "ARCHITECTURE.md",
    ROOT / "docs" / "AGENT_ARCHITECTURE.md",
    ROOT / "docs" / "CONTEXT.md",
    ROOT / "docs" / "STATUS.md",
    ROOT / "docs" / "internal" / "AGENTS.md",
]

FORBIDDEN_24_RE = re.compile(r"\b24\s+(?:AI\s+)?(?:specialist\s+)?agents\b", re.IGNORECASE)
BARE_27_AGENTS_RE = re.compile(r"\b27\s+agents\b", re.IGNORECASE)
BARE_25_SPECIALIST_RE = re.compile(
    r"\b25\s+specialist\s+agents\b(?!\s*\(public catalog\)|\s+in the public AGENTS catalog)",
    re.IGNORECASE,
)


def test_code_agent_counts_match_canonical_truth() -> None:
    """Verify 27 canonical keys + 3 aliases = 30 registered, and 25 in public AGENTS catalog."""
    assert len(CANONICAL_AGENT_KEYS) == 27
    assert len(AGENT_KEY_ALIASES) == 3
    assert len(all_registered_keys()) == 30
    assert len(AGENTS) == 25
    assert AGENT_COUNT == 25


def test_public_surfaces_reconcile_27_30_25_agent_counts() -> None:
    """Every public surface must cite the unified disclosure and have zero stale counts."""
    for path in SURFACES:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        assert CANONICAL_DISCLOSURE in text, (
            f"{rel} is missing the canonical 27/30/25 agent disclosure"
        )
        assert not FORBIDDEN_24_RE.search(text), f"{rel} still mentions stale 24-agent wording"
        assert not BARE_27_AGENTS_RE.search(text), f"{rel} has unqualified '27 agents'"
        assert not BARE_25_SPECIALIST_RE.search(text), (
            f"{rel} has '25 specialist agents' without public-catalog qualification"
        )


def test_active_docs_have_no_unqualified_agent_counts() -> None:
    """Active architecture docs must not contain stale 24 or unqualified 25/27 counts."""
    for path in ACTIVE_ARCHITECTURE_DOCS:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        assert not FORBIDDEN_24_RE.search(text), f"{rel} still mentions stale 24-agent wording"
        assert not BARE_27_AGENTS_RE.search(text), f"{rel} has unqualified '27 agents'"
        assert not BARE_25_SPECIALIST_RE.search(text), (
            f"{rel} has '25 specialist agents' without public-catalog qualification"
        )
