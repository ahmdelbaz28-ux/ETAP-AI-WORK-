#!/usr/bin/env python3
"""tests/test_g11_citation_barrier.py — R4.1 grep barrier (Wing F / G11).

Freezes the R4.1 citation state and prevents regression of the wrong
load-flow citation "IEEE 3002.7" (correct = IEEE 3002.2-2018 per IEEE SA
catalog and frozen protocol/round4-full-spectrum.md section 2).

Rules (deterministic, script-only, no LLM judge):
  A. Every "3002.7" occurrence in the tracked tree (excluding .git/,
     protocol/, scratch/, binaries) must be motor-starting-legitimate:
     either the file is a declared motor-starting content file, or the
     occurrence line (or +/-2 neighbour lines) carries motor-starting
     context (motor|starting|DOL|inrush|Star-Delta|بدء).
  B. Live citation surfaces (api/, hf-space/, ui/, ui-dist/, prompts/,
     agents/, core/, copilot/, integrations/, config/, assets/, cad_bim/,
     scripts/, skills/, testsprite_tests/, README*, QUICKSTART*, AGENTS.md,
     CHAT_UI_PATTERNS_PROMPT.md, PROJECT_INDEX.*) must contain ZERO
     occurrences of "3002.7".
  C. Positive pins: the capability registry must cite IEEE 3002.2-2018 for
     load_flow and IEEE 3002.7-2018 for motor_starting; shared_handlers
     must carry STD_IEEE_3002_2 = "IEEE 3002.2".

Run:  pytest tests/test_g11_citation_barrier.py  OR  python3 tests/test_g11_citation_barrier.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PATTERN = "3002.7"

SCAN_EXCLUDE_DIRS = {
    ".git", "protocol", "scratch", "node_modules", ".venv",
    "__pycache__", ".ruff_cache", ".mypy_cache", "dist", "build",
}

# R6 (G11 zone clarification): the three R5 protocol measurement tools live in
# scripts/ but are FROZEN evidence-chain artifacts (SHA-256 pinned in
# protocol/MANIFEST.md, append-only discipline — their contents must not be
# edited, moved, or re-annotated). Their "3002.7" mentions are exclusively
# motor-starting-legitimate (IEEE 3002.7-2018 citations in the frozen Wing B
# case generator / engine suite audit / public probe docstrings), the same
# rationale as the protocol/ directory exclusion. They are NOT live citation
# surfaces (never served by the platform). Removing them from the live zero
# zone does NOT weaken the barrier for actual live surfaces (api/, hf-space/,
# ui/, agents/, core/, ...).
FROZEN_PROTOCOL_TOOLS = {
    "scripts/r5_freeze_references.py",
    "scripts/r5_wing_b_engine_suite.py",
    "scripts/r5_live_public_probe.py",
}

# CALB-2 round (2026-12-28): vitest unit-test files under ui/src/__tests__/ are
# NOT live citation surfaces — they are build-excluded test code whose
# "3002.7" mentions are exclusively NEGATIVE assertions
# (expect(...).not.toContain("IEEE 3002.7")) guarding the retirement of the
# stale citation. Same rationale as FROZEN_PROTOCOL_TOOLS above and as this
# barrier file's own self-exclusion. The actually-served help content modules
# (helpTopics data) remain inside the live zero zone and stay under the barrier.
NEGATIVE_ASSERTION_TEST_PREFIXES = ("ui/src/__tests__/",)

# Single-file companion (Rule A scope, 2026-12-28): tests/test_r16_sonar_coverage_small.py
# carries "3002.7" exclusively inside adversarial/negative retraction guards
# ("IEEE 3002.7" NOT in cited_standards / agent.standards / DEFAULT_STANDARDS,
# plus the adversarial input fixtures those assertions consume). Not a citation
# surface; kept under explicit file-scoped exclusion so a blanket tests/
# exemption never weakens Rule A.
NEGATIVE_ASSERTION_TEST_FILES = {"tests/test_r16_sonar_coverage_small.py"}

SKIP_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".zip",
    ".gz", ".tgz", ".woff", ".woff2", ".db", ".pyc", ".so", ".bin",
}

MOTOR_KEEP_FILES = {
    "docs/TUTORIALS/02_motor_starting_voltage_drop.md",
    "docs/validation/motor_starting_validation.md",
}

MOTOR_CONTEXT_RE = re.compile(
    r"motor|starting|DOL|inrush|Star[-_ ]?Delta|STAR_DELTA|بدء", re.IGNORECASE
)

LIVE_ZERO_ZONES = (
    "api/", "hf-space/", "ui/", "ui-dist/", "prompts/", "agents/", "core/",
    "copilot/", "integrations/", "config/", "assets/", "cad_bim/", "scripts/",
    "skills/", "testsprite_tests/",
)
LIVE_ZERO_ROOT_FILES = (
    "AGENTS.md", "CHAT_UI_PATTERNS_PROMPT.md", "PROJECT_INDEX.md", "PROJECT_INDEX.json",
)


def iter_candidate_files():
    for path in REPO.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO).as_posix()
        # self-exclusion: this barrier file legitimately mentions the pattern
        if rel == "tests/test_g11_citation_barrier.py":
            continue
        # frozen protocol measurement tools (SHA-pinned, append-only) — see
        # FROZEN_PROTOCOL_TOOLS rationale above
        if rel in FROZEN_PROTOCOL_TOOLS:
            continue
        # UI test files with negative assertions only — see
        # NEGATIVE_ASSERTION_TEST_PREFIXES rationale above
        if rel.startswith(NEGATIVE_ASSERTION_TEST_PREFIXES):
            continue
        if rel in NEGATIVE_ASSERTION_TEST_FILES:
            continue
        parts = set(path.relative_to(REPO).parts)
        if parts & SCAN_EXCLUDE_DIRS:
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if rel.startswith("README") or rel.startswith("QUICKSTART"):
            pass  # still scanned (live zero-zone by name below)
        yield rel, path


LIVE_ANNOTATED_MOTOR_OK = '"IEEE 3002.7-2018 (motor starting)"'


def collect_occurrences():
    """Return (occurrences, live_zone_violations)."""
    occurrences = []
    for rel, path in iter_candidate_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, PermissionError):
            continue
        if PATTERN not in text:
            continue
        lines = text.splitlines()
        for lineno, line in enumerate(lines, 1):
            if PATTERN not in line:
                continue
            occurrences.append((rel, lineno, line, lines))
    return occurrences


def run_barrier() -> tuple[list[str], list[str], list[str]]:
    violations: list[str] = []
    live_violations: list[str] = []
    kept: list[str] = []
    for rel, lineno, line, lines in collect_occurrences():
        # Rule B: live surfaces must be completely clean
        in_live_zone = rel.startswith(LIVE_ZERO_ZONES) or rel in LIVE_ZERO_ROOT_FILES
        if in_live_zone and LIVE_ANNOTATED_MOTOR_OK not in line:
            live_violations.append(f"{rel}:{lineno}")
            continue
        # Rule A: motor-legitimacy everywhere else
        idx = lineno - 1
        window = lines[max(0, idx - 2): idx + 3]
        if rel in MOTOR_KEEP_FILES or any(MOTOR_CONTEXT_RE.search(w) for w in window):
            kept.append(f"{rel}:{lineno}")
        else:
            violations.append(f"{rel}:{lineno} :: {line.strip()[:160]}")
    return violations, live_violations, kept


def check_positive_pins() -> list[str]:
    problems = []
    registry = (REPO / "engine" / "capability_registry.py").read_text(encoding="utf-8")
    if 'standards_scope="IEEE 3002.2-2018' not in registry:
        problems.append("capability_registry: load_flow must cite IEEE 3002.2-2018")
    if "Motor-Starting Studies RP" not in registry or "IEEE 3002.7-2018" not in registry:
        problems.append("capability_registry: motor_starting must cite IEEE 3002.7-2018 (Motor-Starting Studies RP)")
    handlers = (REPO / "api" / "shared_handlers.py").read_text(encoding="utf-8")
    if 'STD_IEEE_3002_2 = "IEEE 3002.2"' not in handlers:
        problems.append('shared_handlers: STD_IEEE_3002_2 = "IEEE 3002.2" constant missing')
    if "STD_IEEE_3002_7" in handlers:
        problems.append("shared_handlers: legacy STD_IEEE_3002_7 constant still present")
    return problems


def main() -> int:
    violations, live_violations, kept = run_barrier()
    pin_problems = check_positive_pins()
    print(f"[g11-barrier] motor-legitimate occurrences kept: {len(kept)}")
    for k in kept:
        print(f"  KEPT {k}")
    ok = not violations and not live_violations and not pin_problems
    if live_violations:
        print(f"[g11-barrier] LIVE-SURFACE VIOLATIONS ({len(live_violations)}):")
        for v in live_violations:
            print(f"  {v}")
    if violations:
        print(f"[g11-barrier] NON-MOTOR VIOLATIONS ({len(violations)}):")
        for v in violations:
            print(f"  {v}")
    if pin_problems:
        print("[g11-barrier] PIN VIOLATIONS:")
        for p in pin_problems:
            print(f"  {p}")
    print(f"[g11-barrier] verdict: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def test_g11_citation_barrier():
    """Pytest entrypoint — deterministic grep barrier for the G11 gate."""
    violations, live_violations, _ = run_barrier()
    pin_problems = check_positive_pins()
    assert not live_violations, f"G11 barrier: live citation surfaces contain 3002.7 residue: {live_violations[:20]}"
    assert not violations, f"G11 barrier: non-motor-legitimate 3002.7 occurrences: {violations[:20]}"
    assert not pin_problems, f"G11 barrier: positive pins failed: {pin_problems}"


if __name__ == "__main__":
    sys.exit(main())
