"""
tests/test_github_branch_protection_blocker.py

Unit tests verifying dynamic branch protection probe and fail-closed behavior
in scripts/test_all_engineering_capabilities.py.
"""

from __future__ import annotations

import json
import subprocess
from unittest.mock import patch

from scripts.test_all_engineering_capabilities import check_github_branch_protection_blocker


def test_branch_protection_blocker_when_branch_is_protected():
    with patch("subprocess.check_output") as mock_co:
        def side_effect(cmd, **kwargs):
            if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
                return "main\n"
            if "branches/main" in cmd[2]:
                return json.dumps({"name": "main", "protected": True})
            if "environments/staging" in cmd[2]:
                return json.dumps({"deployment_branch_policy": {"protected_branches": True}})
            return "{}"

        mock_co.side_effect = side_effect
        res = check_github_branch_protection_blocker()
        assert res is None, f"Expected None when branch is protected, got: {res}"


def test_branch_protection_blocker_when_environment_does_not_require_protection():
    with patch("subprocess.check_output") as mock_co:
        def side_effect(cmd, **kwargs):
            if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
                return "feature-branch\n"
            if "branches/feature-branch" in cmd[2]:
                return json.dumps({"name": "feature-branch", "protected": False})
            if "environments/staging" in cmd[2]:
                return json.dumps({"deployment_branch_policy": {"protected_branches": False}})
            return "{}"

        mock_co.side_effect = side_effect
        res = check_github_branch_protection_blocker()
        assert res is None, f"Expected None when policy does not require protected branches, got: {res}"


def test_branch_protection_blocker_when_policy_requires_protection_and_branch_unprotected():
    with patch("subprocess.check_output") as mock_co:
        def side_effect(cmd, **kwargs):
            if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
                return "infra/staging-environment-bootstrap\n"
            if "branches/infra/staging-environment-bootstrap" in cmd[2]:
                return json.dumps({"name": "infra/staging-environment-bootstrap", "protected": False})
            if "environments/staging" in cmd[2]:
                return json.dumps({"deployment_branch_policy": {"protected_branches": True}})
            return "{}"

        mock_co.side_effect = side_effect
        res = check_github_branch_protection_blocker()
        assert res is not None
        assert "BLOCKED_INFRASTRUCTURE: GITHUB_ENVIRONMENT_BRANCH_PROTECTION_POLICY" in res
        assert "protected=false" in res
        assert "infra/staging-environment-bootstrap" in res


def test_branch_protection_blocker_fails_closed_on_probe_exception():
    with patch("subprocess.check_output") as mock_co:
        mock_co.side_effect = subprocess.CalledProcessError(1, ["gh", "api"], output="HTTP 403 Forbidden")
        res = check_github_branch_protection_blocker()
        assert res is not None
        assert "BLOCKED_INFRASTRUCTURE: GITHUB_ENVIRONMENT_BRANCH_PROTECTION_POLICY_PROBE_FAILED" in res
        assert "failing closed" in res
