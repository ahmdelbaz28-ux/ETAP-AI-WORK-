"""
tests/test_vercel_staging_isolation.py — Regression test for Staging Vercel workspace isolation.

Validates:
1. prepare_staging_deployment creates isolated staging .vercel/project.json inside target directory.
2. Root repo .vercel/project.json is never overwritten or mutated.
3. Production project ID in root is strictly preserved.
4. Temporary workspace isolation guarantees zero production configuration contamination.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.deploy_staging_vercel import (
    PROD_PROJECT_ID,
    STAGING_ORG_ID,
    STAGING_PROJECT_ID,
    prepare_staging_deployment,
)


def test_prepare_staging_deployment_preserves_root_vercel_project_json(tmp_path: Path):
    """Verify that deployment preparation writes solely into target_dir and leaves root .vercel/project.json untouched."""
    repo_root = Path(__file__).resolve().parent.parent
    root_vercel_file = repo_root / ".vercel" / "project.json"

    # 1. Capture exact state of root .vercel/project.json before execution
    before_content = root_vercel_file.read_text(encoding="utf-8") if root_vercel_file.is_file() else None

    # 2. Execute staging preparation targeting an isolated temporary directory
    target_deploy_dir = tmp_path / "staging_isolated_deploy"
    target_deploy_dir.mkdir(parents=True, exist_ok=True)

    result_dir = prepare_staging_deployment(repo_root, target_deploy_dir)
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
