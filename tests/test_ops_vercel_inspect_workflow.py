"""tests/test_ops_vercel_inspect_workflow.py — policy of the read-only Vercel inspection tool.

Context (2026-12-31): the "Vercel" commit status has failed on every push to
main since 2026-12-30 (first failing head c2d8b8357), while the CD pipeline's
own `vercel build --prod` + `vercel deploy --prebuilt --prod` succeeds for the
very same commits and serves the production alias. The Vercel build log of the
failed git-integration deployment is protected by Vercel Authentication and is
only readable with VERCEL_TOKEN — a GitHub Secret — so the read calls must run
on a GitHub runner (.github/workflows/ops-vercel-inspect.yml).

This file pins the tool's safety contract:
  * dispatch-only, no permissions, no checkout, bounded timeout;
  * only three read-only Vercel endpoints are ever called (never `/env`);
  * the project `env` map is never printed (allow-list of build settings only);
  * every log line passes through a redactor before it reaches the run log;
  * the deployment reference input is validated before it reaches a URL.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

WF = Path(".github/workflows/ops-vercel-inspect.yml")


def _doc() -> dict:
    assert WF.exists(), "the read-only Vercel inspection workflow must exist"
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def _script(doc: dict) -> str:
    return "\n".join(step.get("run", "") for step in doc["jobs"]["inspect"]["steps"])


def test_workflow_is_dispatch_only_without_permissions_or_checkout():
    doc = _doc()
    triggers = doc.get("on", doc.get(True))  # PyYAML reads the bare `on:` key as True
    assert triggers is not None and set(triggers) == {"workflow_dispatch"}
    assert "deployment_ref" in triggers["workflow_dispatch"]["inputs"]
    assert doc["permissions"] == {}, "an inspection tool needs no token permissions"
    job = doc["jobs"]["inspect"]
    assert 0 < job["timeout-minutes"] <= 15
    assert all("uses" not in step for step in job["steps"]), "no checkout / third-party actions"


def test_only_the_three_read_only_vercel_endpoints_are_called():
    script = _script(_doc())
    paths = re.findall(r'"(/v\d+/[^"]+)"', script)
    assert paths, "the script must call the Vercel REST API through explicit paths"
    for path in paths:
        assert path.startswith(("/v13/deployments/", "/v9/projects/", "/v3/deployments/")), path
        assert "/env" not in path, "the project environment map must never be requested"
    assert "urlopen(Request(" not in script.replace("urllib.request.Request(", "")


def test_deployment_ref_is_validated_and_log_lines_are_redacted():
    script = _script(_doc())
    assert re.search(r"ALLOWED_REF\s*=\s*re\.compile\(", script), (
        "the free-text input must be validated"
    )
    assert "if not ALLOWED_REF.match(ref):" in script
    assert "def redact(" in script and "print(redact(line)" in script
    assert "SECRETISH" in script and "LONG_RUN" in script


def test_project_env_is_never_dumped():
    script = _script(_doc())
    for forbidden in (
        "json.dumps(p)",
        "print(p)",
        "json.dumps(project)",
        'p.get("env")',
        'p["env"]',
    ):
        assert forbidden not in script, forbidden
    assert '"commandForIgnoringBuildStep"' in script, (
        "build settings come from an explicit allow-list"
    )


def test_the_token_reaches_the_script_only_through_the_environment():
    text = WF.read_text(encoding="utf-8")
    assert "VERCEL_TOKEN: ${{ secrets.VERCEL_TOKEN }}" in text
    script = _script(_doc())
    assert "secrets." not in script, "secrets must not be interpolated into the script body"
