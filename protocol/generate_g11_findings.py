#!/usr/bin/env python3
"""protocol/generate_g11_findings.py — deterministic G11 (Wing F) citation scanner.

Scans the repository (excluding protocol/) for the wrong load-flow citation
'IEEE 3002.7' (correct = IEEE 3002.2-2018 per IEEE SA catalog) and writes
protocol/round4-g11-findings.json with per-file, per-line register.

Gate rule (Wing F / G11): after the R4.1 mechanical sweep, the total
occurrence count in live disclosure surfaces MUST be 0; this script is the
reproducible measurement instrument (grep -F, no fuzzy matching).

Usage: python3 protocol/generate_g11_findings.py
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "protocol" / "round4-g11-findings.json"
PATTERN = "3002.7"

CATEGORY_RULES = [
    ("api_surface_live", ["api/shared_handlers.py", "api/pe_stamp.py", "api/services/export_generator.py", "api/ai_ml.py", "core/study_engine.py"]),
    ("hf_space_landing", ["hf-space/app.py", "hf-space/README.md"]),
    ("agents_prompts", ["agents/", "prompts/"]),
    ("cad_bim", ["cad_bim/"]),
    ("integrations", ["integrations/"]),
    ("scripts", ["scripts/"]),
    ("tests_contract_pins", ["tests/"]),
    ("docs_and_readme", ["docs/", "README.md", "README.ar.md", "QUICKSTART.ar.md", "PROJECT_INDEX"]),
]


def classify(path: str) -> str:
    for cat, prefixes in CATEGORY_RULES:
        for p in prefixes:
            if path.startswith(p) or path == p:
                return cat
    return "other"


def main() -> None:
    grep = subprocess.run(
        ["grep", "-rnF", PATTERN, ".", "--include=*", "-I", "--exclude-dir=protocol"],
        cwd=REPO, capture_output=True, text=True,
    )
    files: dict[str, dict] = {}
    for line in grep.stdout.splitlines():
        if not line.startswith("./"):
            continue
        rel = line[2:].split(":", 1)[0]
        lineno = line.split(":", 1)[1].split(":", 1)[0]
        snippet = line.split(":", 2)[2].strip()[:160] if line.count(":") >= 2 else ""
        entry = files.setdefault(rel, {"category": classify(rel), "occurrences": []})
        entry["occurrences"].append({"line": int(lineno), "snippet": snippet})

    total = sum(len(v["occurrences"]) for v in files.values())

    fixed_clean = True
    for fixed in ("engine/capability_registry.py", "core/study_engine.py"):
        if any(rel.startswith(fixed) for rel in files):
            fixed_clean = False

    doc = {
        "gate": "G11 (Wing F) — standards disclosure audit",
        "round": "R4",
        "generated": "2026-12-25",
        "generator": "protocol/generate_g11_findings.py (deterministic grep -F scan, protocol/ self-excluded)",
        "pattern": "IEEE 3002.7 (wrong citation for load-flow/OPF; correct = IEEE 3002.2-2018 per IEEE SA)",
        "total_occurrences": total,
        "total_files": len(files),
        "fixed_in_d310b736_clean": fixed_clean,
        "remediation_round": "R4.1 (mechanical, category-based sweep + grep barrier test)",
        "note": "Live surfaces (pe_stamp / export_generator / shared_handlers / hf-space landing / prompts) keep serving the wrong citation until R4.1 lands AND production is redeployed (R7 decision = owner).",
        "files": {k: v for k, v in sorted(files.items())},
    }
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    sha = hashlib.sha256(OUT.read_bytes()).hexdigest()
    print(f"findings: {total} occurrences / {len(files)} files; fixed_clean={fixed_clean}; sha256={sha}")


if __name__ == "__main__":
    main()
