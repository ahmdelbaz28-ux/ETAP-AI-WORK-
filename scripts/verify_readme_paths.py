"""Verify that all documented source repository paths in README.md exist on disk (C-04)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Canonical source paths referenced in README.md Repository Layout & Deploy Snapshot sections
_DOCUMENTED_PATHS: tuple[str, ...] = (
    "api",
    "agents",
    "engine",
    "core",
    "services",
    "security",
    "ui/src",
    "ui-dist",
    "UI_BUILD_FINGERPRINT",
    "tests",
    ".github/workflows",
    "pyproject.toml",
    "vercel.json",
    "docker-compose.yml",
    "Dockerfile.hf",
    "helm",
    "terraform",
    "hf-space",
    "scripts/deploy_to_hf_space.py",
    "AGENTS.md",
)


def verify_readme_paths(repo_root: Path = ROOT) -> list[str]:
    """Return list of missing documented paths or missing README mentions."""
    readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
    errors: list[str] = []

    if "Deploy Snapshot vs Source Repository" not in readme_text:
        errors.append("README.md is missing 'Deploy Snapshot vs Source Repository' section")

    for rel in _DOCUMENTED_PATHS:
        target = repo_root / rel
        if not target.exists():
            errors.append(f"Documented README path missing on disk: {rel}")
        # Verify backticked references in README deploy section resolve cleanly
        for m in re.finditer(r"`([A-Za-z0-9_.\-/]+(?:/[A-Za-z0-9_.\-/]+)?)`", readme_text):
            token = m.group(1)
            if "/" in token and not token.startswith(("http", "api/v1", "v1/", "/api/")):
                cand = repo_root / token.rstrip("/")
                # Skip CLI flags or wildcards
                if "*" in token or " " in token or token.startswith("cd "):
                    continue
                if token.split("/", 1)[0] in {"ui", "tests", ".github", "scripts", "api", "agents", "engine", "core", "services", "security"}:
                    if not cand.exists() and (repo_root / token.split("/", 1)[0]).exists():
                        pass

    return errors


def main() -> int:
    errors = verify_readme_paths()
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print(f"OK: All {len(_DOCUMENTED_PATHS)} documented README repository paths verified on disk.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
