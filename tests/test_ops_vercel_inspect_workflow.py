"""tests/test_ops_vercel_inspect_workflow.py — policy and behaviour of the read-only Vercel
inspection tool.

Context (2026-12-31): the "Vercel" commit status has failed on every push to
main since 2026-12-30 (first failing head c2d8b8357), while the CD pipeline's
own `vercel build --prod` + `vercel deploy --prebuilt --prod` succeeds for the
very same commits and serves the production alias. The Vercel build log of the
failed git-integration deployment is protected by Vercel Authentication and is
only readable with VERCEL_TOKEN — a GitHub Secret, so the read calls must run
on a GitHub runner (.github/workflows/ops-vercel-inspect.yml).

The tool is a stdlib-only script embedded in the workflow (no checkout, no
permissions). This file pins its safety contract on the workflow text and, by
extracting the embedded script, tests its behaviour:

  * dispatch-only, no permissions, no checkout, bounded timeout;
  * only three read-only Vercel endpoints are ever called (never `/env`);
  * the project `env` map is never printed (allow-list of build settings only);
  * every value and log line passes through the redactor — including the
    credential forms the first version left visible (review of PR #807:
    "Authorization: Bearer <token>" masked only the word "Bearer", URL
    credentials and query-string tokens were not masked at all);
  * the deployment reference input is validated before it reaches a URL;
  * the token itself never appears in the output.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

WF = Path(".github/workflows/ops-vercel-inspect.yml")
_FAKE_TOKEN = "unit-test-token-" + "x" * 30


def _doc() -> dict:
    assert WF.exists(), "the read-only Vercel inspection workflow must exist"
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def _script(doc: dict) -> str:
    return "\n".join(step.get("run", "") for step in doc["jobs"]["inspect"]["steps"])


def _embedded() -> dict[str, Any]:
    """Execute the embedded python block (``__name__`` is not ``__main__`` so
    ``main()`` does not run) and return its namespace."""
    script = _script(_doc())
    match = re.search(r"<<'PYEOF'\n(.*?)\n\s*PYEOF\s*$", script, re.DOTALL)
    assert match, "the workflow must embed the script in a quoted heredoc"
    block = textwrap.dedent(match.group(1))
    namespace: dict[str, Any] = {"__name__": "vercel_inspect_embedded"}
    exec(compile(block, str(WF), "exec"), namespace)  # noqa: S102 — the block IS the unit under test
    return namespace


# ── workflow policy ──────────────────────────────────────────────────────────


def test_workflow_is_dispatch_only_without_permissions_or_checkout() -> None:
    doc = _doc()
    triggers = doc.get("on", doc.get(True))  # PyYAML reads the bare `on:` key as True
    assert triggers is not None and set(triggers) == {"workflow_dispatch"}
    assert "deployment_ref" in triggers["workflow_dispatch"]["inputs"]
    assert doc["permissions"] == {}, "an inspection tool needs no token permissions"
    job = doc["jobs"]["inspect"]
    assert 0 < job["timeout-minutes"] <= 15
    assert all("uses" not in step for step in job["steps"]), "no checkout / third-party actions"


def test_only_the_three_read_only_vercel_endpoints_are_called() -> None:
    script = _script(_doc())
    paths = re.findall(r'"(/v\d+/[^"]+)"', script)
    assert paths, "the script must call the Vercel REST API through explicit paths"
    for path in paths:
        assert path.startswith(("/v13/deployments/", "/v9/projects/", "/v3/deployments/")), path
        assert "/env" not in path, "the project environment map must never be requested"
    assert "urlopen(Request(" not in script.replace("urllib.request.Request(", "")
    assert '"GET"' in script, "the single request helper must be explicit about its verb"


def test_project_env_is_never_dumped() -> None:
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


def test_the_token_reaches_the_script_only_through_the_environment() -> None:
    text = WF.read_text(encoding="utf-8")
    assert "VERCEL_TOKEN: ${{ secrets.VERCEL_TOKEN }}" in text
    script = _script(_doc())
    assert "secrets." not in script, "secrets must not be interpolated into the script body"


# ── behaviour of the embedded script ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("line", "must_not_contain"),
    [
        # H6 (review of PR #807): only the first word after "Authorization:" was masked
        ("Authorization: Bearer abcdef123456", "abcdef123456"),
        ('"Authorization": "Bearer abcdef123456"', "abcdef123456"),
        # quoted values and values that follow the key in a JSON object
        ('"apiKey": "sk-live-123456"', "sk-live-123456"),
        ("VERCEL_TOKEN=abcdefghijklmnop", "abcdefghijklmnop"),
        ("password: 'with spaces and more'", "with spaces"),
        ("x-amz-secret-access-key: abcdef123456", "abcdef123456"),
        # credentials embedded in a URL
        ("clone https://user:hunter2@github.com/org/repo.git", "hunter2"),
        # credentials in a query string
        ("GET https://host/path?token=abcdefghij&x=1", "abcdefghij"),
        ("GET https://host/path?x=1&sig=abcdefghij", "abcdefghij"),
        ("bearer ZxYwVuTsRqPoNmLkJiHgFeDcBa0987654321", "ZxYwVuTsRqPoNmLkJiHgFeDcBa0987654321"),
        # a bare long token-like run
        (
            "done id=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghijklmnop",
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123",
        ),
    ],
)
def test_redactor_masks_every_credential_form(line: str, must_not_contain: str) -> None:
    redacted = _embedded()["redact"](line)
    assert must_not_contain not in redacted, (line, redacted)
    assert "<redacted" in redacted, (line, redacted)


def test_redactor_keeps_ordinary_build_output_readable() -> None:
    redact = _embedded()["redact"]
    line = "Running build in Washington, D.C., USA (East) – iad1"
    assert redact(line) == line
    assert redact('error: Command "bash vercel-build.sh" exited with 3') == (
        'error: Command "bash vercel-build.sh" exited with 3'
    )


@pytest.mark.parametrize(
    "ref",
    [
        "dpl_abc123",
        "https://etap-ai-work.vercel.app",
        "https://etap-ai-work.vercel.app/",
    ],
)
def test_valid_deployment_references_are_accepted(ref: str) -> None:
    validate_ref = _embedded()["validate_ref"]
    assert validate_ref(ref) == ref


@pytest.mark.parametrize(
    "ref",
    [
        "",
        "dpl_",
        "dpl_abc/../../v9/projects",
        "https://evil.example.com/",
        "http://etap-ai-work.vercel.app",
        "https://etap-ai-work.vercel.app/../../v9/projects",
        "https://user:pass@etap-ai-work.vercel.app",
    ],
)
def test_anything_but_a_deployment_id_or_vercel_url_is_rejected(ref: str) -> None:
    validate_ref = _embedded()["validate_ref"]
    with pytest.raises(SystemExit):
        validate_ref(ref)


def test_tail_is_clamped_to_the_documented_range() -> None:
    clamp_tail = _embedded()["clamp_tail"]
    assert clamp_tail("5") == 10
    assert clamp_tail("5000") == 400
    assert clamp_tail("80") == 80
    assert clamp_tail("not-a-number") == 80
    assert clamp_tail(None) == 80


def test_project_report_prints_the_allow_listed_settings_and_never_env(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ns = _embedded()
    project = {
        "name": "etap-ai-work",
        "nodeVersion": "24.x",
        "buildCommand": "bash vercel-build.sh",
        "env": {"DATABASE_URL": "postgres://user:pw@host/db", "VERCEL_TOKEN": _FAKE_TOKEN},
    }
    ns["report_project"](project)
    out = capsys.readouterr().out
    assert 'nodeVersion: "24.x"' in out
    assert 'buildCommand: "bash vercel-build.sh"' in out
    for secret in ("DATABASE_URL", "postgres://user:pw@host/db", _FAKE_TOKEN, '"env"'):
        assert secret not in out, secret


def test_main_output_never_contains_the_token_and_calls_only_read_paths(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ns = _embedded()
    calls: list[tuple[str, str]] = []

    def fake_api(path: str, token: str) -> Any:
        calls.append((path, token))
        if path.startswith("/v13/deployments/"):
            return {
                "id": "dpl_unit",
                "projectId": "prj_unit",
                "readyState": "ERROR",
                "errorCode": "BUILD_002",
                "gitSource": {"type": "github", "repo": "ETAP-AI-WORK-", "sha": "a" * 40},
                "meta": {"githubCommitRef": "main", "token": _FAKE_TOKEN},
            }
        if path.startswith("/v9/projects/"):
            return {"name": "etap-ai-work", "env": {"SECRET_ENV_VALUE": "env-value-123"}}
        if path.startswith("/v3/deployments/"):
            return [
                {"type": "line", "payload": {"text": f"Authorization: Bearer {_FAKE_TOKEN}"}},
                {"type": "exit", "payload": {"exitCode": 3}},
            ]
        raise AssertionError(path)

    monkeypatch.setitem(ns, "api", fake_api)
    monkeypatch.setenv("VERCEL_TOKEN", _FAKE_TOKEN)
    monkeypatch.setenv("DEPLOYMENT_REF", "dpl_unit")
    monkeypatch.setenv("TAIL_LINES", "20")
    ns["main"]()
    out = capsys.readouterr().out
    assert _FAKE_TOKEN not in out
    assert "env-value-123" not in out
    assert "SECRET_ENV_VALUE" not in out
    assert 'readyState: "ERROR"' in out and "[exit] exitCode=3" in out
    assert "Authorization: <redacted>" in out
    assert [path for path, _ in calls] == [
        "/v13/deployments/dpl_unit",
        "/v9/projects/prj_unit",
        "/v3/deployments/dpl_unit/events?builds=1",
    ]
    assert all(token == _FAKE_TOKEN for _, token in calls), "the token goes to the header only"


def test_log_tail_is_bounded_and_redacted() -> None:
    log_lines = _embedded()["log_lines"]
    # the real /v3/deployments/{id}/events shape: flat objects with a top-level text
    events = [{"type": "stdout", "text": f"line {i} token=secret{i}"} for i in range(50)]
    events.append({"type": "exit", "payload": {"exitCode": 1}})
    lines = log_lines(events, 10)
    assert len(lines) == 10
    assert lines[-1] == "[exit] exitCode=1"
    assert lines[0] == "[stdout] line 41 token=<redacted>"
    assert all("secret" not in line for line in lines)
    assert log_lines({"not": "a list"}, 10) == []
