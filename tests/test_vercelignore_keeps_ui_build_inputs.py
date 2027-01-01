"""tests/test_vercelignore_keeps_ui_build_inputs.py — every file the UI build imports must
survive the Vercel ignore rules.

Why (owner round 2027-01-01, item 8): the Vercel git-integration build has failed on every
push to main since c2d8b8357 with `Command "bash vercel-build.sh" exited with 3`. The build
log (deployment dpl_DiwvyQjB29kLQpBq93rQgHqfe6gE) shows the real cause:

    [UNRESOLVED_IMPORT] Could not resolve '../../../config/llm-provider-policy.json'
    in src/lib/model-capabilities.ts

`.vercelignore` excluded the whole `config/` directory and every `*.json`, so the policy
file the UI bundles never reached the Vercel builder. The CD path is unaffected because
`vercel build` runs on the full checkout before the upload.

The ignore rules are evaluated with git's own engine (`git check-ignore --no-index` on a
temporary copy), which follows the same gitignore syntax Vercel documents.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI_SRC = ROOT / "ui" / "src"
JSON_IMPORT_RE = re.compile(r"""from\s+["']([^"']+\.json)["']""")

git = shutil.which("git")
pytestmark = pytest.mark.skipif(git is None, reason="git is required to evaluate ignore rules")


def _ignored_paths(tmp_path: Path, rules: str, paths: list[str]) -> set[str]:
    """The subset of ``paths`` that the ignore ``rules`` exclude (git's engine)."""
    work = tmp_path / "ig"
    work.mkdir()
    subprocess.run([git, "init", "-q", str(work)], check=True, capture_output=True)  # noqa: S603
    (work / ".gitignore").write_text(rules, encoding="utf-8")
    for rel in paths:
        target = work / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    proc = subprocess.run(
        [git, "check-ignore", "--no-index", "--", *paths],  # noqa: S603 — fixed argv, no shell
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    return set(proc.stdout.split())


def _json_imported_from_outside_src() -> list[str]:
    """Repo-relative paths of every JSON file that UI sources import from outside `ui/src`."""
    found: list[str] = []
    for source in UI_SRC.rglob("*.ts*"):
        text = source.read_text(encoding="utf-8", errors="replace")
        for spec in JSON_IMPORT_RE.findall(text):
            if spec.startswith("."):
                resolved = (source.parent / spec).resolve()
                try:
                    rel = resolved.relative_to(ROOT).as_posix()
                except ValueError:
                    continue
                if not rel.startswith("ui/src/"):
                    found.append(rel)
    return sorted(set(found))


def test_the_ignore_engine_is_exercised(tmp_path: Path):
    assert _ignored_paths(tmp_path, "*.json\n", ["a.json", "b.txt"]) == {"a.json"}


def test_the_ui_does_import_json_from_outside_its_source_tree():
    assert "config/llm-provider-policy.json" in _json_imported_from_outside_src()


def test_every_json_the_ui_imports_survives_the_vercel_ignore_rules(tmp_path: Path):
    rules = (ROOT / ".vercelignore").read_text(encoding="utf-8")
    build_inputs = _json_imported_from_outside_src()
    assert build_inputs, "no out-of-tree JSON imports found — the scan is broken"
    ignored = _ignored_paths(tmp_path, rules, build_inputs)
    assert not ignored, (
        f"files the UI bundles are excluded from the Vercel build: {sorted(ignored)}"
    )


def test_the_vercel_build_manifests_are_kept_and_private_config_stays_out(tmp_path: Path):
    rules = (ROOT / ".vercelignore").read_text(encoding="utf-8")
    kept = [
        "vercel.json",
        "package.json",
        "ui/package.json",
        "ui/vite.config.ts",
        "config/llm-provider-policy.json",
    ]
    excluded = ["PROJECT_INDEX.json", "config/other.json", "schemas/example.json"]
    ignored = _ignored_paths(tmp_path, rules, kept + excluded)
    assert ignored == set(excluded), f"ignored={sorted(ignored)}"


def test_a_directory_rule_never_hides_a_re_included_build_input():
    """A `/config/` rule cannot be re-included per file; the rule must stay `/config/*`."""
    rules = (ROOT / ".vercelignore").read_text(encoding="utf-8").splitlines()
    assert "/config/" not in rules
    assert "/config/*" in rules
    assert "!/config/llm-provider-policy.json" in rules
