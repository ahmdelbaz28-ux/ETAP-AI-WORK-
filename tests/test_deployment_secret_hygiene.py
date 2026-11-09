"""
tests/test_deployment_secret_hygiene.py — Secret Hygiene & Credential Exposure Regression Tests.

Ensures no hard-coded provider tokens (Vercel, Cloudflare, GitHub, Supabase, Hugging Face)
exist in deployment or execution scripts. Fails closed without printing or exposing
matching secret values.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Token regexes for active secrets (excluding regex pattern definitions themselves)
SECRET_PATTERNS: Dict[str, re.Pattern] = {
    "Vercel Token": re.compile(r"""['"]vcp_[a-zA-Z0-9]{30,}['"]"""),
    "Cloudflare Token": re.compile(r"""['"]cfut_[a-zA-Z0-9]{30,}['"]"""),
    "GitHub PAT": re.compile(r"""['"]github_pat_[a-zA-Z0-9_]{30,}['"]"""),
    "Supabase Key": re.compile(r"""['"]sbp_[a-zA-Z0-9]{30,}['"]"""),
    "HuggingFace Token": re.compile(r"""['"]hf_[a-zA-Z0-9]{30,}['"]"""),
}

# Files that legitimately contain regex definitions or redaction patterns
ALLOWLIST_SCANNER_FILES = {
    "security_scan.py",
    "check_bundle_secrets.py",
    "verify_sse_stream.py",
    "test_complete_user_experience.py",
    "setup_env.py",
    "test_deployment_secret_hygiene.py",
}


def scan_file_for_hardcoded_secrets(path: Path) -> List[Tuple[int, str]]:
    """Scan a single file for hard-coded secret assignments.

    Returns a list of (line_number, secret_type) WITHOUT exposing the secret string.
    """
    findings = []
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return findings

    for line_idx, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        # Skip pure comments
        if stripped.startswith("#") or stripped.startswith("//") or stripped.startswith("*"):
            continue
        for secret_type, pattern in SECRET_PATTERNS.items():
            if pattern.search(line):
                findings.append((line_idx, secret_type))
    return findings


def test_no_hardcoded_tokens_in_deployment_scripts():
    """Verify that deployment and automation scripts contain zero hardcoded provider secrets."""
    scripts_dir = REPO_ROOT / "scripts"
    target_extensions = {".py", ".sh", ".js", ".ps1", ".bat"}
    all_findings = []

    for file_path in scripts_dir.iterdir():
        if file_path.is_file() and file_path.suffix.lower() in target_extensions:
            if file_path.name in ALLOWLIST_SCANNER_FILES:
                continue
            findings = scan_file_for_hardcoded_secrets(file_path)
            for line_no, sec_type in findings:
                all_findings.append(f"{file_path.name}:{line_no} [{sec_type}]")

    assert not all_findings, (
        "Security violation: Hard-coded provider secrets detected in scripts without rotation:\n"
        + "\n".join(all_findings)
    )


def test_deploy_staging_worker_no_cfut_token():
    """Verify deploy_staging_worker.py has no hardcoded Cloudflare token."""
    worker_script = REPO_ROOT / "scripts" / "deploy_staging_worker.py"
    findings = scan_file_for_hardcoded_secrets(worker_script)
    assert not findings, f"Hardcoded secret detected in deploy_staging_worker.py: {findings}"


def test_deploy_staging_vercel_no_vcp_token():
    """Verify deploy_staging_vercel.py has no hardcoded Vercel token."""
    vercel_script = REPO_ROOT / "scripts" / "deploy_staging_vercel.py"
    findings = scan_file_for_hardcoded_secrets(vercel_script)
    assert not findings, f"Hardcoded secret detected in deploy_staging_vercel.py: {findings}"


def test_deploy_staging_worker_fails_closed_when_env_var_missing(monkeypatch):
    """Verify deploy_staging_worker raises RuntimeError if CLOUDFLARE_API_TOKEN is missing."""
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_API_TOKEN", raising=False)

    from scripts.deploy_staging_worker import deploy_staging_worker

    with pytest.raises(RuntimeError, match="CLOUDFLARE_API_TOKEN"):
        deploy_staging_worker(verify_only=False)


def test_deploy_staging_vercel_fails_closed_when_env_var_missing(monkeypatch):
    """Verify deploy_staging_vercel main() returns 1 if VERCEL_TOKEN is missing."""
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    monkeypatch.delenv("STAGING_VERCEL_TOKEN", raising=False)

    from scripts.deploy_staging_vercel import main

    monkeypatch.setattr("sys.argv", ["deploy_staging_vercel.py"])
    exit_code = main()
    assert exit_code == 1
