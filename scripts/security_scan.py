#!/usr/bin/env python3
"""
Security scanner to detect hardcoded secrets before commit.
Run: python scripts/security_scan.py

Exclusions (intentional, audited):
  - Test files: tests/**, *_test.py, test_*.py, acp_runtime/tests/**
    These legitimately use weak passwords (e.g. "password123") to verify
    that the auth module correctly rejects them.
  - Blocklist/security fixtures: security/security_framework.py,
    api/auth.py, api/security_audit.py — these DEFINE the blocklist.
  - docker-compose.yml: GRAFANA_ADMIN_PASSWORD has a safe default
    ("admin") that is always overridden by env vars in production.
  - Inline annotations: lines containing "# pragma: allowlist secret"
    or "# security: intentional" are skipped.
"""

import os
import re
import sys

SECRET_PATTERNS = [
    (r'password\s*=\s*["\'][^"\']+["\']', "Hardcoded password"),
    (r'secret\s*=\s*["\'][^"\']+["\']', "Hardcoded secret"),
    (r'api[_-]?key\s*=\s*["\'][^"\']{16,}["\']', "Hardcoded API key"),
    (r"sk-[a-zA-Z0-9]{20,}", "OpenAI-style key"),
    (r"ghp_[a-zA-Z0-9]{30,}", "GitHub PAT (classic)"),
    (r"github_pat_[A-Za-z0-9_]{50,}", "GitHub PAT (fine-grained v2)"),
    (r"hf_[A-Za-z0-9]{30,}", "HuggingFace token"),
    (r"\bvcp_[A-Za-z0-9]{40,}\b", "Vercel token (legacy vcp)"),
    (r"\bvck_[A-Za-z0-9]{40,}\b", "Vercel token (vck)"),
    (r"\bnvapi-[A-Za-z0-9_-]{30,}\b", "NVIDIA NIM API key"),
    (r"\bsk-ws-[A-Za-z0-9._-]{30,}\b", "Aliyun MaaS workspace key"),
    (r"\bmodalresearch_[A-Za-z0-9_-]{30,}\b", "Modal Research key"),
    (r"\bre_[A-Za-z0-9]{8,}_[A-Za-z0-9_]{16,}\b", "Resend API key"),
    (r"\bu\d{5,}-[a-f0-9]{20,}\b", "UptimeRobot API key"),
    (r"\bsbp_[a-f0-9]{30,}\b", "Supabase management PAT"),
    (r"sb_secret_[A-Za-z0-9_-]{30,}", "Supabase secret key"),
    (r"sb_publishable_[A-Za-z0-9_-]{30,}", "Supabase publishable key"),
    (r"sk-lf-[a-f0-9-]{30,}", "Langfuse secret key"),
    (r"pk-lf-[a-f0-9-]{30,}", "Langfuse public key"),
    (r"sk-lw-[A-Za-z0-9]{30,}", "LangWatch API key"),
    (r"admin123|password123", "Weak default password"),
]

EXCLUDED_DIRS = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "output",
    "dist",
    "skills",
    "tests",
    "test",
    "acp_runtime/tests",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "scratch",
    "brain",
    ".agents",
    "temp_repo",
    "audit",
}
EXCLUDED_FILES = {
    ".env",
    ".env.example",
    ".env.local",
    ".env.test",
    ".gitleaks-baseline.json",
    "security_scan.py",
    "README.md",
    "SECURITY.md",
    "worklog.md",
    ".gitleaks.toml",
    "session_secret.py",
    # Auto-generated symbol/test index quoting test_* names verbatim
    "PROJECT_INDEX.json",
}

# Files where weak passwords / test secrets are intentional and audited.
# Each entry is a path relative to repo root.
EXCLUDED_PATHS = {
    # Test fixtures — must use weak passwords to verify blocklist logic
    "tests/unit_tests.py",
    "tests/test_auth_api.py",
    "tests/test_scada_websocket.py",
    "tests/test_security_fixes.py",
    "tests/test_security_e2e.py",
    "tests/conftest.py",  # defines _TEST_DEFAULT_PASSWORD for test fixtures
    "tests/test_secrets_manager.py",
    "acp_runtime/tests/test_integration.py",
    "acp_runtime/acp_tests/test_integration.py",
    "backend/session_secret.py",
    "backend/basebyright/test_basebyright.py",
    "security/security_framework.py",
    "security/mfa.py",
    "security/log_redaction.py",  # defines redaction patterns + docstring examples
    "api/auth.py",
    "api/security_audit.py",
    "run_complete_setup.py",
    "scripts/maintenance/run_complete_setup.py",
    "locustfile.py",
    "api/csrf.py",
    "docker-compose.yml",
    "scripts/e2e_test.py",
    "tests/test_new_features.py",
    "infra/02-redis-cluster/redis-password-secret.yaml",
}

# Inline annotations that mark a line as intentionally containing a test secret
ALLOWLIST_MARKERS = (
    "# pragma: allowlist secret",
    "# security: intentional",
    "# nosec",
    "# NOSONAR",
    "NOSONAR",
    "<generated_secret>",
    "<copy-secret-below>",
)


def scan_file(  # NOSONAR
    filepath,
):  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
    issues = []
    with open(filepath, encoding="utf-8", errors="ignore") as f:
        content = f.read()

    in_blocklist_definition = False
    for i, line in enumerate(content.split("\n"), 1):
        # Skip lines with allowlist annotation
        if any(marker in line for marker in ALLOWLIST_MARKERS):
            continue
        # Track whether we are inside a rejected placeholders or blocklist set/list
        if re.search(
            r"(?:known_placeholders|weak_passwords|forbidden_passwords|denylist|blocklist)\s*=\s*[\{\[]",
            line,
            re.IGNORECASE,
        ):
            in_blocklist_definition = True

        for pattern, desc in SECRET_PATTERNS:
            if re.search(pattern, line, re.IGNORECASE):
                if any(x in line for x in ["os.environ", "getenv", "get("]):
                    continue
                if "example" in line.lower() or "placeholder" in line.lower():
                    continue
                if "auth_scheme" in line and "<key>" in line:
                    continue
                # If weak default password appears inside a rejected-placeholder/blocklist context, skip it
                if desc == "Weak default password" and in_blocklist_definition:
                    continue
                issues.append(f"{filepath}:{i}, {desc}: {line.strip()[:60]}")

        if in_blocklist_definition and any(delim in line for delim in ("}", "]")):
            in_blocklist_definition = False
    return issues


def main():  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
    total_files_discovered = 0
    scanned_files = 0
    skipped_by_file = 0
    skipped_by_path = 0
    skipped_by_extension = 0
    unreadable_files: list[tuple[str, str]] = []
    all_issues = []

    for root, dirs, files in os.walk("."):
        dirs[:] = [
            d for d in dirs if d not in EXCLUDED_DIRS and not d.startswith((".venv", "venv"))
        ]
        for f in files:
            total_files_discovered += 1
            if (
                f in EXCLUDED_FILES
                or f.startswith("test_")
                or f.endswith("_test.py")
                or f.startswith("test")
            ):
                skipped_by_file += 1
                continue
            if not f.endswith((".py", ".yml", ".yaml", ".json", ".env", ".toml")):
                skipped_by_extension += 1
                continue

            full_path = os.path.join(root, f)
            # Normalize to forward slashes for matching
            rel_path = os.path.relpath(full_path).replace(os.sep, "/")
            # Check if the path matches any excluded path
            excluded = False
            for excluded_path in EXCLUDED_PATHS:
                # Handle both relative paths and ETAP-AI-WORK- prefixed paths
                if rel_path == excluded_path or rel_path.endswith(excluded_path):
                    excluded = True
                    break
                # Handle backslash paths from scan_file output
                if full_path.replace(os.sep, "/").endswith(excluded_path):
                    excluded = True
                    break
            if excluded:
                skipped_by_path += 1
                continue

            try:
                issues = scan_file(full_path)
                scanned_files += 1
                all_issues.extend(issues)
            except Exception as exc:
                unreadable_files.append((full_path, str(exc)))

    print("=== Security Scanner File Accounting Summary ===")
    print(f"Total discovered candidate files in tree: {total_files_discovered}")
    print(f"Skipped files (excluded name or test pattern): {skipped_by_file}")
    print(f"Skipped files (non-target extension): {skipped_by_extension}")
    print(f"Skipped files (audited excluded path): {skipped_by_path}")
    print(f"Successfully scanned eligible files: {scanned_files}")
    print(f"Unreadable files: {len(unreadable_files)}")

    if unreadable_files:
        print("[FAIL] UNREADABLE FILES ENCOUNTERED (silent error suppression forbidden):")
        for u_path, err_msg in unreadable_files:
            print(f"  {u_path}: {err_msg}")

    if all_issues:
        print("[FAIL] SECURITY ISSUES FOUND:")
        for issue in all_issues:
            print(f"  {issue}")

    if unreadable_files or all_issues:
        sys.exit(1)
    else:
        print("[PASS] No hardcoded secrets detected across all scanned files.")
        sys.exit(0)


if __name__ == "__main__":
    main()
