"""tests/test_public_signup_role_policy.py — owner decision 2026-12-31 (item 3).

Public registration grants the read-only ``viewer`` role — the fail-closed
default in api/auth.py (``ETAP_PUBLIC_SIGNUP_ROLE``). Both CD workflows push
``ETAP_PUBLIC_SIGNUP_ROLE`` to their Space, so they must:

* default to ``viewer`` (they used to override the default with ``engineer``);
* set the variable BEFORE the push that triggers the rebuild — a rebuild reads
  the variables present when it starts, so a variable set after the push may
  not reach the new container;
* prove the decision in production: the post-deploy smoke must assert the
  configured role instead of accepting either role.

The script-level tests drive ``run_smoke_pipeline`` with a scripted HTTP layer.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(".github/workflows")
PROD = WORKFLOWS / "cd.yml"
STAGING = WORKFLOWS / "cd-staging.yml"
SMOKE = Path("scripts/post_deploy_smoke.py")
BASE = "https://smoke.invalid"
UI = "https://ui.invalid"


def _doc(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _job_with_signup_step(doc: dict) -> list[dict]:
    for job in doc["jobs"].values():
        names = [str(step.get("name", "")) for step in job.get("steps", [])]
        if any(name.startswith("Set public-signup role Space variable") for name in names):
            return job["steps"]
    raise AssertionError("no job sets the ETAP_PUBLIC_SIGNUP_ROLE Space variable")


@pytest.mark.parametrize("path", [PROD, STAGING], ids=["cd", "cd-staging"])
def test_default_signup_role_is_viewer(path: Path):
    defaults = re.findall(
        r'os\.environ\.get\("ETAP_PUBLIC_SIGNUP_ROLE",\s*"([a-z]+)"\)', path.read_text("utf-8")
    )
    assert defaults, "the workflow must set the Space variable explicitly"
    assert set(defaults) == {"viewer"}, f"public signup must default to viewer, got {defaults}"


@pytest.mark.parametrize("path", [PROD, STAGING], ids=["cd", "cd-staging"])
def test_signup_role_variable_is_set_before_the_push(path: Path):
    names = [str(step.get("name", "")) for step in _job_with_signup_step(_doc(path))]
    role_step = next(i for i, name in enumerate(names) if name.startswith("Set public-signup role"))
    push_step = next(i for i, name in enumerate(names) if name.startswith("Push staged"))
    assert role_step < push_step, "the rebuild triggered by the push must already see the variable"


def test_production_smoke_asserts_the_configured_signup_role():
    text = PROD.read_text(encoding="utf-8")
    assert "SMOKE_EXPECTED_SIGNUP_ROLE: viewer" in text
    script = SMOKE.read_text(encoding="utf-8")
    assert 'os.getenv("SMOKE_EXPECTED_SIGNUP_ROLE")' in script


# ── the smoke script itself ───────────────────────────────────────────────────


def _load_smoke(
    monkeypatch: pytest.MonkeyPatch, *, me_role: str, write_status: int, expected: str | None
):
    spec = importlib.util.spec_from_file_location("post_deploy_smoke_under_test", SMOKE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    logs: list[str] = []
    monkeypatch.setattr(mod, "_log", logs.append)
    if expected is None:
        monkeypatch.delenv("SMOKE_EXPECTED_SIGNUP_ROLE", raising=False)
    else:
        monkeypatch.setenv("SMOKE_EXPECTED_SIGNUP_ROLE", expected)

    def fake_request(
        url: str,
        method: str = "GET",
        headers: dict | None = None,
        data: dict | None = None,
        timeout: int = 20,
    ):
        if url == f"{BASE}/healthz":
            return 200, {"status": "ok", "database": "ok", "redis": "ok"}, {}
        if url == f"{BASE}/version":
            return 200, {"version": "2.4.2", "commit_sha": "abc"}, {}
        if url == f"{BASE}/api/v1/csrf/token":
            return 200, {"csrf_token": "csrf-token"}, {}
        if url == f"{BASE}/api/v1/auth/register":
            return 201, {"id": "u1"}, {}
        if url == f"{BASE}/api/v1/auth/login":
            return 200, {"access_token": "jwt"}, {}
        if url == f"{BASE}/api/v1/auth/me":
            return 200, {"user": {"role": me_role}}, {}
        if url == f"{BASE}/api/v1/projects" and method == "POST":
            return write_status, {"detail": "denied"}, {}
        if url == f"{BASE}/api/v1/projects":
            return 200, [], {}
        if url == f"{BASE}/api/v1/studies/run":
            return 200, {"success": True, "results": {"converged": True}}, {}
        if url == UI:
            return 200, {}, {}
        return 404, {}, {}

    monkeypatch.setattr(mod, "_request", fake_request)
    ok = mod.run_smoke_pipeline(base_url=BASE, ui_url=UI, api_key="key")
    return ok, logs


def test_smoke_passes_when_the_live_role_matches_the_configured_viewer(monkeypatch):
    ok, logs = _load_smoke(monkeypatch, me_role="viewer", write_status=403, expected="viewer")
    assert ok, logs
    assert any("viewer write denied with 403" in line for line in logs)


def test_smoke_fails_when_production_still_grants_engineer(monkeypatch):
    """The decision must be proven live: an ``engineer`` signup is a broken contract."""
    ok, logs = _load_smoke(monkeypatch, me_role="engineer", write_status=201, expected="viewer")
    assert not ok
    assert any("SMOKE_EXPECTED_SIGNUP_ROLE" in line for line in logs), logs


def test_smoke_without_expected_role_keeps_the_per_role_contract(monkeypatch):
    """Unset expectation → behaviour is unchanged: each role is checked against its own contract."""
    assert _load_smoke(monkeypatch, me_role="engineer", write_status=201, expected=None)[0]
    assert not _load_smoke(monkeypatch, me_role="engineer", write_status=403, expected=None)[0]
    assert _load_smoke(monkeypatch, me_role="viewer", write_status=403, expected=None)[0]
    assert not _load_smoke(monkeypatch, me_role="viewer", write_status=201, expected=None)[0]


@pytest.mark.parametrize("path", [PROD, STAGING], ids=["cd", "cd-staging"])
def test_a_failed_role_variable_set_fails_the_deploy(path: Path):
    """Fail closed: a deploy must never continue with a stale signup role."""
    text = path.read_text(encoding="utf-8")
    assert "::warning::Could not set ETAP_PUBLIC_SIGNUP_ROLE" not in text
    assert "::error::Could not set ETAP_PUBLIC_SIGNUP_ROLE" in text


def test_staging_proves_the_signup_role_live_with_the_production_smoke():
    doc = _doc(STAGING)
    smoke_steps = [
        step
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
        if "post_deploy_smoke.py" in str(step.get("run", ""))
    ]
    assert smoke_steps, "staging must run the post-deploy smoke"
    run = smoke_steps[0]["run"]
    assert "SMOKE_EXPECTED_SIGNUP_ROLE=viewer" in run
    assert 'SMOKE_BASE_URL="$STAGING_ORIGIN"' in run
    # The script defaults SMOKE_UI_URL to the PRODUCTION UI — staging must pin its own.
    assert 'SMOKE_UI_URL="$STAGING_UI"' in run
    # the job already exports the staging engineering key as API_KEY; a literal
    # 16+ character value here would also trip scripts/security_scan.py
    assert 'ENGINEERING_SERVICE_API_KEY="$API_KEY"' in run
    assert "STAGING_ENG_KEY" not in run  # no such variable exists in this job
