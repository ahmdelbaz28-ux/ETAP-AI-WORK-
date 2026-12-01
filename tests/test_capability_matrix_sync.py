"""W-10 — Ensure docs/CAPABILITY_TRUTH_MATRIX.md stays synchronized with runtime registries."""

from __future__ import annotations

from pathlib import Path

from scripts.gen_capability_matrix import build_capability_matrix_markdown

ROOT = Path(__file__).resolve().parent.parent


def test_capability_truth_matrix_is_up_to_date() -> None:
    """docs/CAPABILITY_TRUTH_MATRIX.md must match live CapabilityRegistry, FeatureFlags, and AGENTS."""
    doc_path = ROOT / "docs" / "CAPABILITY_TRUTH_MATRIX.md"
    assert doc_path.is_file(), "docs/CAPABILITY_TRUTH_MATRIX.md is missing; run scripts/gen_capability_matrix.py"
    expected = build_capability_matrix_markdown()
    actual = doc_path.read_text(encoding="utf-8")
    assert actual == expected, (
        "docs/CAPABILITY_TRUTH_MATRIX.md is out of sync; regenerate via python scripts/gen_capability_matrix.py"
    )
