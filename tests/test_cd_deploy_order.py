"""tests/test_cd_deploy_order.py — the API is never deployed alone.

Owner decision 2027-01-02 (closed beta, item 1): when the UI deployment (``deploy-vercel``)
fails, the API deployment (``deploy-hf``) must not run, so production never pairs a new API
with an old UI. CD runs 1937-1969 deployed the API on every merge while the UI job failed.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CD = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "cd.yml"


def _jobs() -> dict:
    return yaml.safe_load(CD.read_text(encoding="utf-8"))["jobs"]


def test_the_api_deploy_needs_the_ui_deploy():
    needs = _jobs()["deploy-hf"]["needs"]
    assert "deploy-vercel" in needs, needs


def test_the_smoke_gate_needs_both_deploys():
    needs = _jobs()["smoke-and-health-gate"]["needs"]
    assert {"deploy-hf", "deploy-vercel"} <= set(needs), needs


def test_no_job_deploys_the_api_before_the_ui():
    """Nothing else may deploy the API: the only step that pushes the HF Space is in deploy-hf."""
    pushers = [
        name
        for name, job in _jobs().items()
        for step in job.get("steps", [])
        if str(step.get("name", "")).startswith("Push staged set to HF Space")
    ]
    assert pushers == ["deploy-hf"], pushers
