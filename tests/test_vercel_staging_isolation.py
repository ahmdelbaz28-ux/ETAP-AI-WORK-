"""
tests/test_vercel_staging_isolation.py — Regression tests for Staging Vercel workspace isolation.

Validates:
1. prepare_staging_deployment creates isolated staging .vercel/project.json inside target directory.
2. Root repo .vercel/project.json is never overwritten or mutated.
3. Failed deployment preserves root project configuration.
4. No credential appears in subprocess command-line arguments.
5. No hardcoded credential fallback exists in deploy_staging_vercel.py.
6. Unexpected or production project identity blocks deployment.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts.deploy_staging_vercel import (
    PROD_PROJECT_ID,
    STAGING_ORG_ID,
    STAGING_PROJECT_ID,
    main,
    prepare_staging_deployment,
    validate_target_project,
)


def test_prepare_staging_deployment_preserves_root_vercel_project_json(tmp_path: Path):
    """Verify that deployment preparation writes solely into target_dir and leaves root .vercel/project.json untouched."""
    repo_root = Path(__file__).resolve().parent.parent
    root_vercel_file = repo_root / ".vercel" / "project.json"

    # 1. Capture exact state of root .vercel/project.json before execution
    before_content = root_vercel_file.read_text(encoding="utf-8") if root_vercel_file.is_file() else None

    # 2. Execute staging preparation targeting an isolated temporary directory + dist dir
    target_deploy_dir = tmp_path / "staging_isolated_deploy"
    target_deploy_dir.mkdir(parents=True, exist_ok=True)
    fake_dist_dir = tmp_path / "dist"
    fake_dist_dir.mkdir(parents=True, exist_ok=True)
    (fake_dist_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    # Root repo must always be rejected as target_dir
    with pytest.raises(ValueError, match="Refusing to run prepare_staging_deployment in repository root"):
        prepare_staging_deployment(repo_root, fake_dist_dir)

    result_dir = prepare_staging_deployment(target_deploy_dir, fake_dist_dir)
    assert result_dir == target_deploy_dir

    # 3. Verify isolated workspace contains staging configuration
    staging_project_file = target_deploy_dir / ".vercel" / "project.json"
    assert staging_project_file.is_file(), "Staging .vercel/project.json was not generated in target dir"
    staging_data = json.loads(staging_project_file.read_text(encoding="utf-8"))
    assert staging_data["projectId"] == STAGING_PROJECT_ID
    assert staging_data["orgId"] == STAGING_ORG_ID

    # 4. Verify output directory and config.json exist in target directory
    staging_output_config = target_deploy_dir / ".vercel" / "output" / "config.json"
    assert staging_output_config.is_file()
    config_data = json.loads(staging_output_config.read_text(encoding="utf-8"))
    assert config_data["version"] == 3

    # 5. INVARIANT: Root .vercel/project.json MUST be exactly identical before and after
    after_content = root_vercel_file.read_text(encoding="utf-8") if root_vercel_file.is_file() else None
    assert after_content == before_content, "CRITICAL: Root .vercel/project.json was mutated by staging deployment!"

    if after_content is not None:
        root_data = json.loads(after_content)
        assert root_data.get("projectId") == PROD_PROJECT_ID, "Production project ID in root was contaminated"


def test_failed_deployment_preserves_root_project_json(monkeypatch, tmp_path: Path):
    """Verify that even when deployment fails, root .vercel/project.json remains byte-for-byte unchanged."""
    from scripts import deploy_staging_vercel

    repo_root = Path(__file__).resolve().parent.parent
    root_vercel_file = repo_root / ".vercel" / "project.json"
    before_content = root_vercel_file.read_text(encoding="utf-8") if root_vercel_file.is_file() else None

    fake_dist = tmp_path / "ui" / "dist"
    fake_dist.mkdir(parents=True, exist_ok=True)
    (fake_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "docs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(deploy_staging_vercel, "REPO_ROOT", tmp_path)

    # Set mock environment
    monkeypatch.setenv("VERCEL_TOKEN", "mock_dummy_token_12345")

    # Mock validate_target_project and build_fresh_ui to succeed cleanly
    monkeypatch.setattr(
        "scripts.deploy_staging_vercel.validate_target_project",
        lambda *args, **kwargs: {"id": STAGING_PROJECT_ID, "name": "etap-ai-work-staging"},
    )
    monkeypatch.setattr(
        "scripts.deploy_staging_vercel.build_fresh_ui",
        lambda *_args, **_kwargs: {"index.html": {"sha256": "0" * 64, "size_bytes": 13}},
    )

    # Force subprocess.run to fail
    def failing_subprocess(*args, **kwargs):
        mock_res = MagicMock()
        mock_res.returncode = 1
        mock_res.stderr = "Simulated deployment failure"
        mock_res.stdout = ""
        return mock_res

    monkeypatch.setattr("subprocess.run", failing_subprocess)

    with pytest.raises(RuntimeError, match="Vercel deployment failed"):
        deploy_staging_vercel.deploy_staging_vercel("mock_dummy_token_12345", "a" * 40)

    after_content = root_vercel_file.read_text(encoding="utf-8") if root_vercel_file.is_file() else None
    assert after_content == before_content, "Root .vercel/project.json was altered on failed deployment!"


def test_no_credentials_in_subprocess_args(monkeypatch, tmp_path: Path):
    """Verify credentials are never passed as command-line arguments to subprocess."""
    from scripts import deploy_staging_vercel

    fake_dist = tmp_path / "ui" / "dist"
    fake_dist.mkdir(parents=True, exist_ok=True)
    (fake_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "docs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(deploy_staging_vercel, "REPO_ROOT", tmp_path)

    secret_token = "secret_unique_test_token_abc987xyz"
    monkeypatch.setenv("VERCEL_TOKEN", secret_token)

    monkeypatch.setattr(
        "scripts.deploy_staging_vercel.validate_target_project",
        lambda *args, **kwargs: {"id": STAGING_PROJECT_ID, "name": "etap-ai-work-staging"},
    )
    monkeypatch.setattr(
        "scripts.deploy_staging_vercel.build_fresh_ui",
        lambda *_args, **_kwargs: {"index.html": {"sha256": "0" * 64, "size_bytes": 13}},
    )
    monkeypatch.setattr(
        "scripts.deploy_staging_vercel.verify_live_alias_bundle",
        lambda *_args, **_kwargs: {"alias_serves_fresh_bundle": True},
    )

    captured_cmds = []

    def mock_subprocess_run(cmd, *args, **kwargs):
        captured_cmds.append((cmd, kwargs.get("env", {})))
        res = MagicMock()
        res.returncode = 0
        res.stdout = "https://etap-ai-work-staging.vercel.app"
        res.stderr = ""
        return res

    monkeypatch.setattr("subprocess.run", mock_subprocess_run)

    res = main(["--sha", "a" * 40])
    assert res == 0
    assert len(captured_cmds) > 0

    for cmd, env in captured_cmds:
        cmd_str = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        assert secret_token not in cmd_str, "CRITICAL: Secret token leaked in subprocess command line arguments!"
        # Verify token was passed through env
        if "vercel" in cmd_str.lower():
            assert env.get("VERCEL_TOKEN") == secret_token, "Token was not provided via environment"


def test_no_hardcoded_token_fallback():
    """Verify scripts/deploy_staging_vercel.py contains zero hardcoded token fallbacks."""
    repo_root = Path(__file__).resolve().parent.parent
    script_path = repo_root / "scripts" / "deploy_staging_vercel.py"
    source = script_path.read_text(encoding="utf-8")

    assert "vcp_" not in source, "Found hardcoded Vercel personal token in deploy_staging_vercel.py"
    assert "vck_" not in source, "Found hardcoded Vercel token in deploy_staging_vercel.py"


def test_unexpected_or_production_project_identity_blocks_deployment(monkeypatch):
    """Verify validate_target_project strictly rejects production or unexpected project IDs."""
    from scripts import deploy_staging_vercel

    def _mock_client_returning(project_id: str):
        class DummyResp:
            status_code = 200
            text = ""

            @staticmethod
            def json():
                return {"id": project_id, "name": "mismatched-project"}

        class DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, *_args, **_kwargs):
                return DummyResp()

        return DummyClient

    monkeypatch.setattr(deploy_staging_vercel.httpx, "Client", _mock_client_returning(PROD_PROJECT_ID))
    with pytest.raises(RuntimeError, match="Target project ID mismatch"):
        validate_target_project("token")

    monkeypatch.setattr(deploy_staging_vercel.httpx, "Client", _mock_client_returning("prj_foreign_random_id"))
    with pytest.raises(RuntimeError, match="Target project ID mismatch"):
        validate_target_project("token")
