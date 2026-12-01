"""Unit tests for staging deployment helper guards in scripts/stage_and_push_to_staging_hf.py.

Verifies:
- Clean working tree enforcement
- Staging branch context enforcement (allows authorized branches, rejects unauthorized)
- Candidate SHA hex format and HEAD match validation
- Strict target space validation (enforces Staging Space, rejects Production Space)
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts.stage_and_push_to_staging_hf import (
    PROD_SPACE,
    TARGET_SPACE,
    verify_candidate_sha_matches_head,
    verify_clean_working_tree,
    verify_staging_branch_context,
    verify_target_space,
)


def test_verify_clean_working_tree_passes_when_clean():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "status", "--porcelain"],
            returncode=0,
            stdout="",
            stderr="",
        )
        # Should not raise
        verify_clean_working_tree(Path("."))


def test_verify_clean_working_tree_fails_on_dirty():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "status", "--porcelain"],
            returncode=0,
            stdout=" M scripts/test.py\n?? untracked.txt\n",
            stderr="",
        )
        with pytest.raises(RuntimeError, match="working tree has uncommitted or untracked changes"):
            verify_clean_working_tree(Path("."))


def test_verify_staging_branch_context_passes_on_staging_branch():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "rev-parse", "--abbrev-ref", "HEAD"],
            returncode=0,
            stdout="infra/staging-environment-bootstrap\n",
            stderr="",
        )
        branch = verify_staging_branch_context(Path("."))
        assert branch == "infra/staging-environment-bootstrap"


def test_verify_staging_branch_context_passes_on_main_branch():
    """Post-rev14 release governance retired infra/staging-environment-bootstrap and authorized main."""
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "rev-parse", "--abbrev-ref", "HEAD"],
            returncode=0,
            stdout="main\n",
            stderr="",
        )
        branch = verify_staging_branch_context(Path("."))
        assert branch == "main"


def test_verify_staging_branch_context_rejects_unauthorized_non_main():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "rev-parse", "--abbrev-ref", "HEAD"],
            returncode=0,
            stdout="feature/unauthorized-branch\n",
            stderr="",
        )
        with pytest.raises(RuntimeError, match="is not authorized for staging deployment"):
            verify_staging_branch_context(Path("."))


def test_verify_candidate_sha_matches_head_success():
    valid_sha = "0123456789abcdef0123456789abcdef01234567"
    with patch("scripts.stage_and_push_to_staging_hf.get_current_git_head", return_value=valid_sha):
        # Case 1: no explicit sha requested -> defaults to HEAD
        assert verify_candidate_sha_matches_head(Path("."), None) == valid_sha
        assert verify_candidate_sha_matches_head(Path("."), "") == valid_sha

        # Case 2: explicit sha matches HEAD
        assert verify_candidate_sha_matches_head(Path("."), valid_sha) == valid_sha
        assert verify_candidate_sha_matches_head(Path("."), valid_sha.upper()) == valid_sha


def test_verify_candidate_sha_matches_head_rejects_non_hex():
    with patch("scripts.stage_and_push_to_staging_hf.get_current_git_head", return_value="invalid_head_sha"):
        with pytest.raises(ValueError, match="not a valid 40-character hexadecimal string"):
            verify_candidate_sha_matches_head(Path("."), None)

    valid_sha = "0123456789abcdef0123456789abcdef01234567"
    with patch("scripts.stage_and_push_to_staging_hf.get_current_git_head", return_value=valid_sha):
        with pytest.raises(ValueError, match="not a valid 40-character hexadecimal string"):
            verify_candidate_sha_matches_head(Path("."), "short_sha")


def test_verify_candidate_sha_matches_head_rejects_mismatch():
    head_sha = "0123456789abcdef0123456789abcdef01234567"
    other_sha = "ffffffffffffffffffffffffffffffffffffffff"
    with patch("scripts.stage_and_push_to_staging_hf.get_current_git_head", return_value=head_sha):
        with pytest.raises(RuntimeError, match="Candidate SHA mismatch"):
            verify_candidate_sha_matches_head(Path("."), other_sha)


def test_verify_target_space_enforces_staging_and_rejects_prod():
    # Valid Staging Space passes
    verify_target_space(TARGET_SPACE)
    verify_target_space("bazahmedux/AHMEDETAP")

    # Production Space is strictly rejected
    with pytest.raises(RuntimeError, match="Cannot deploy to production Space"):
        verify_target_space(PROD_SPACE)
    with pytest.raises(RuntimeError, match="Cannot deploy to production Space"):
        verify_target_space("ahmdelbaz28/AhmedETAP-Platform")

    # Arbitrary other space rejected
    with pytest.raises(RuntimeError, match="Target Space must be strictly"):
        verify_target_space("other-org/other-space")
