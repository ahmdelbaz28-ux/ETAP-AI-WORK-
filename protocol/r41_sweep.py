#!/usr/bin/env python3
"""protocol/r41_sweep.py — R4.1 mechanical remediation of the G11 register.

Sweeps the wrong load-flow citation "IEEE 3002.7" (correct load-flow RP =
IEEE 3002.2-2018, verified against the IEEE SA catalog) from every live
citation surface, while PRESERVING the legitimate motor-starting citations
(IEEE 3002.7-2018 Clause 7.2 = Motor-Starting Studies RP — the only correct
home of 3002.7 per frozen protocol/round4-full-spectrum.md section 2).

Deterministic rules (no fuzzy matching, no LLM):
  1. Never touch .git/, protocol/, scratch/, node_modules, .venv, __pycache__.
  2. MOTOR_KEEP_FILES are skipped entirely (motor-starting content).
  3. engine/benchmarks/ieee_cases.py: a "3002.7" line is replaced ONLY when
     the line matches LOAD_FLOW_LINE_RE; motor-clause lines are preserved.
  4. Everywhere else: a line containing "3002.7" is rewritten via the
     SUBSTITUTIONS ladder UNLESS MOTOR_CONTEXT_RE matches the line itself or
     one of its +/-2 neighbour lines (motor-starting context = keep).
  5. Semantic special cases (frozen, explicit):
       - api/shared_handlers.py: STD_IEEE_3002_7 -> STD_IEEE_3002_2 rename
         (constant name + value), keeping SUPPORTED_STANDARDS coherent.
       - api/ai_ml.py: bare "IEEE 3002.7" in standards_covered becomes
         "IEEE 3002.7-2018 (motor starting)" (truthful, motor-context).
       - engine/capability_registry.py: motor_starting standards_scope is
         aligned with frozen section 2 map (IEEE 3002.7-2018 primary +
         IEEE 399-1997 legacy).
       - docs/GLOSSARY.md: the mis-headed "#### IEEE 3002.7" entry becomes
         "#### IEEE 3002.2" (load-flow RP) and a correct "#### IEEE 3002.7"
         motor-starting entry is added.

After the sweep the script performs a fresh repository-wide scan and writes
protocol/round4-g11-post-sweep.json (new evidence file; the original
protocol/round4-g11-findings.json register is append-only evidence and is
NEVER modified). Exit code 0 iff every remaining occurrence is
motor-starting-legitimate and live LF surfaces are clean.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "protocol" / "round4-g11-post-sweep.json"
PATTERN = "3002.7"
SCAN_EXCLUDE_DIRS = {".git", "protocol", "scratch", "node_modules", ".venv", "__pycache__", ".ruff_cache", ".mypy_cache"}

MOTOR_KEEP_FILES = {
    "docs/TUTORIALS/02_motor_starting_voltage_drop.md",
    "docs/validation/motor_starting_validation.md",
}

LOAD_FLOW_LINE_RE = re.compile(
    r"alsac|stott|newton[-_ ]?raphson|power\s+flow|opf|load[-_\s]?flow|تدفق|power system analysis",
    re.IGNORECASE,
)

MOTOR_CONTEXT_RE = re.compile(
    r"motor|starting|DOL|inrush|Star[-_ ]?Delta|STAR_DELTA|بدء", re.IGNORECASE
)

SUBSTITUTIONS = [
    ("#ieee-30027", "#ieee-30022"),
    ("IEEE Std 3002.7-2018", "IEEE Std 3002.2-2018"),
    ("IEEE Std 3002.7", "IEEE Std 3002.2"),
    ("IEEE 3002.7-2018", "IEEE 3002.2-2018"),
    ("IEEE 3002.7", "IEEE 3002.2"),
    ("3002.7", "3002.2"),
]

SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".zip",
                 ".gz", ".tgz", ".woff", ".woff2", ".db", ".pyc", ".so", ".bin"}


def iter_candidate_files():
    for path in REPO.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO).as_posix()
        parts = set(path.relative_to(REPO).parts)
        if parts & SCAN_EXCLUDE_DIRS:
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        yield rel, path


def scan_all() -> dict[str, list[dict]]:
    """Fresh grep-equivalent scan: {rel_path: [{line, text}, ...]}."""
    found: dict[str, list[dict]] = {}
    for rel, path in iter_candidate_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, PermissionError):
            continue
        if PATTERN not in text:
            continue
        hits = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if PATTERN in line:
                hits.append({"line": lineno, "text": line})
        if hits:
            found[rel] = hits
    return found


def apply_generic_file(rel: str, path: Path, lines: list[dict]) -> tuple[int, list[int]]:
    """Generic context-aware replacement. Returns (replaced_count, kept_motor_lines).

    Precedence per line:
      1. ui-dist/** bundles (minified single-line files): replace ALL — the
         register shows every 3002.7 there is a display string for the
         load-flow surface (motor citations in the UI use IEEE 399).
      2. Line matches LOAD_FLOW_LINE_RE -> replace all 3002.7 tokens on the
         line (an LF-marked line's 3002.7 tokens are LF citations; verified
         against the full register — motor citations live on pure motor lines).
      3. Motor context within +/-2 lines -> keep.
      4. Otherwise replace.
    """
    text_lines = path.read_text(encoding="utf-8").splitlines()
    replaced = 0
    kept = []
    force_all = rel.startswith("ui-dist/")
    for hit in lines:
        idx = hit["line"] - 1
        line = text_lines[idx]
        if not force_all:
            window = text_lines[max(0, idx - 2): idx + 3]
            if LOAD_FLOW_LINE_RE.search(line):
                pass  # rule 2: replace below
            elif any(MOTOR_CONTEXT_RE.search(w) for w in window):
                kept.append(hit["line"])
                continue
        new_line = line
        for old, new in SUBSTITUTIONS:
            new_line = new_line.replace(old, new)
        if new_line != line:
            text_lines[idx] = new_line
            replaced += 1
    if replaced:
        path.write_text("\n".join(text_lines) + "\n", encoding="utf-8")
    return replaced, kept


def special_shared_handlers(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    n = text.count("STD_IEEE_3002_7")
    text = text.replace("STD_IEEE_3002_7", "STD_IEEE_3002_2")
    text = text.replace('STD_IEEE_3002_2 = "IEEE 3002.7"', 'STD_IEEE_3002_2 = "IEEE 3002.2"')
    path.write_text(text, encoding="utf-8")
    return n


def special_ai_ml(path: Path) -> int:
    lines = path.read_text(encoding="utf-8").splitlines()
    changed = 0
    for i, line in enumerate(lines):
        if '"IEEE 3002.7",' in line:
            lines[i] = line.replace('"IEEE 3002.7",', '"IEEE 3002.7-2018 (motor starting)",')
            changed += 1
    if changed:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return changed


def special_registry(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    old_scope = 'standards_scope="IEEE 399-1997 Chapter 9 & Chapter 10 (Induction Motor Dynamic Simulation & Voltage Dip Analysis)",'
    new_scope = 'standards_scope="IEEE 3002.7-2018 Clause 7.2 (Motor-Starting Studies RP) + IEEE 399-1997 Ch.9 & Ch.10 (legacy dynamics)",'
    old_desc = 'description="Dynamic and static motor starting voltage dip assessment per IEEE 399-1997 (Production validated).",'
    new_desc = 'description="Dynamic and static motor starting voltage dip assessment per IEEE 3002.7-2018 (Motor-Starting Studies RP) with IEEE 399-1997 legacy dynamics (Production validated).",'
    n = 0
    if old_scope in text:
        text = text.replace(old_scope, new_scope)
        n += 1
    if old_desc in text:
        text = text.replace(old_desc, new_desc)
        n += 1
    path.write_text(text, encoding="utf-8")
    return n


GLOSSARY_OLD = """#### IEEE 3002.7
IEEE Recommended Practice for Conducting Load Flow Studies in Industrial and Commercial Power Systems. Specifies Newton-Raphson and Fast-Decoupled convergence tolerances, bus classifications (Slack, PV, PQ), and voltage profile criteria."""

GLOSSARY_NEW = """#### IEEE 3002.2
IEEE Recommended Practice for Conducting Load-Flow Studies and Analysis of Industrial and Commercial Power Systems (2018). Specifies Newton-Raphson and Fast-Decoupled convergence tolerances, bus classifications (Slack, PV, PQ), and voltage profile criteria.

#### IEEE 3002.7
IEEE Recommended Practice for Conducting Motor-Starting Studies and Analysis of Industrial and Commercial Power Systems (2018). Governs motor-starting voltage dip profiles, DOL and reduced-voltage (Star-Delta) starting inrush assessment, and dynamic acceleration analysis (Clause 7.2)."""


def special_glossary(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    if GLOSSARY_OLD in text:
        text = text.replace(GLOSSARY_OLD, GLOSSARY_NEW)
        path.write_text(text, encoding="utf-8")
        return 1
    return 0


def main() -> int:
    scan = scan_all()
    total_before = sum(len(v) for v in scan.values())
    print(f"[scan] {total_before} occurrences / {len(scan)} files (fresh scan)")

    replaced_total = 0
    kept_motor: dict[str, list[int]] = {}
    skipped_files = 0

    for rel in sorted(scan):
        path = REPO / rel
        if rel in MOTOR_KEEP_FILES:
            skipped_files += 1
            kept_motor[rel] = [h["line"] for h in scan[rel]]
            continue
        if rel == "api/shared_handlers.py":
            replaced_total += special_shared_handlers(path)
            continue
        if rel == "api/ai_ml.py":
            replaced_total += special_ai_ml(path)
            continue
        if rel == "engine/capability_registry.py":
            # registry: motor_starting scope alignment only; no generic sweep needed
            # (current registry lines contain no 3002.7)
            replaced_total += special_registry(path)
            continue
        if rel == "docs/GLOSSARY.md":
            replaced_total += special_glossary(path)
            continue
        if rel == "engine/benchmarks/ieee_cases.py":
            # line-level rule: only LF-keyword lines
            text_lines = path.read_text(encoding="utf-8").splitlines()
            changed = 0
            for hit in scan[rel]:
                idx = hit["line"] - 1
                if LOAD_FLOW_LINE_RE.search(text_lines[idx]):
                    new_line = text_lines[idx]
                    for old, new in SUBSTITUTIONS:
                        new_line = new_line.replace(old, new)
                    if new_line != text_lines[idx]:
                        text_lines[idx] = new_line
                        changed += 1
                else:
                    kept_motor.setdefault(rel, []).append(hit["line"])
            if changed:
                path.write_text("\n".join(text_lines) + "\n", encoding="utf-8")
            replaced_total += changed
            continue
        rep, kept = apply_generic_file(rel, path, scan[rel])
        replaced_total += rep
        if kept:
            kept_motor[rel] = kept

    # Registry motor_starting scope alignment runs unconditionally (the registry
    # may contain no 3002.7 residue and still need the section-2 alignment).
    if not any(rel == "engine/capability_registry.py" for rel in scan):
        replaced_total += special_registry(REPO / "engine" / "capability_registry.py")

    print(f"[sweep] replaced {replaced_total} occurrence lines; motor-legitimate kept in {len(kept_motor)} files")

    # fresh post-sweep scan
    post = scan_all()
    leftovers: dict[str, list[dict]] = {}
    violations: list[dict] = []
    for rel, hits in sorted(post.items()):
        path = REPO / rel
        text_lines = path.read_text(encoding="utf-8").splitlines()
        for hit in hits:
            idx = hit["line"] - 1
            window = text_lines[max(0, idx - 2): idx + 3]
            if rel in MOTOR_KEEP_FILES or any(MOTOR_CONTEXT_RE.search(w) for w in window):
                leftovers.setdefault(rel, []).append({"line": hit["line"], "text": hit["text"].strip()[:200]})
            else:
                violations.append({"file": rel, "line": hit["line"], "text": hit["text"].strip()[:200]})

    total_left = sum(len(v) for v in leftovers.values())
    clean = len(violations) == 0
    doc = {
        "gate": "G11 (Wing F) — post-R4.1 sweep verification",
        "round": "R4.1",
        "generator": "protocol/r41_sweep.py (deterministic; fresh scan; protocol/ self-excluded)",
        "pattern": "3002.7",
        "occurrences_before": total_before,
        "files_before": len(scan),
        "replaced_lines": replaced_total,
        "motor_legitimate_kept": {k: v for k, v in sorted(kept_motor.items())},
        "remaining_occurrences": total_left,
        "remaining_files": len(leftovers),
        "violations_non_motor_leftovers": violations,
        "verdict": "PASS — zero non-motor leftovers" if clean else "FAIL",
        "remaining": {k: v for k, v in sorted(leftovers.items())},
    }
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    sha = hashlib.sha256(OUT.read_bytes()).hexdigest()
    print(f"[post-sweep] remaining {total_left} (all motor-legitimate={clean}); evidence sha256={sha[:16]}")
    if not clean:
        for v in violations[:40]:
            print(f"  VIOLATION {v['file']}:{v['line']} :: {v['text'][:140]}")
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
