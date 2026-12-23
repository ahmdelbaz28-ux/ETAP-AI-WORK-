#!/usr/bin/env python3
"""
scripts/stage_and_push_to_staging_hf.py — Tracked deployment script for dedicated Staging Hugging Face Space.

Targets exclusively the dedicated Staging Space: bazahmedux/AHMEDETAP.
Strictly forbidden from targeting production Space: ahmdelbaz28/AhmedETAP-Platform.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

TARGET_SPACE = "bazahmedux/AHMEDETAP"
PROD_SPACE = "ahmdelbaz28/AhmedETAP-Platform"


def _on_rm_error(func, path, exc_info):
    """Clear readonly bit and retry file/directory removal on Windows."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        pass


_HEX_40_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def verify_target_space(space_name: str) -> None:
    """Ensure target space is strictly the staging space and not production or invalid."""
    s = (space_name or "").strip()
    if PROD_SPACE.lower() in s.lower():
        raise RuntimeError(f"CRITICAL: Prohibited target space! Cannot deploy to production Space: {space_name}")
    if s.lower() != TARGET_SPACE.lower():
        raise RuntimeError(f"CRITICAL: Target Space must be strictly '{TARGET_SPACE}', received: '{space_name}'")


def verify_clean_working_tree(repo_root: Path) -> None:
    """Ensure working tree is completely clean before staging or deployment."""
    res = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    if res.stdout.strip():
        raise RuntimeError(
            "Refusing to stage/deploy: working tree has uncommitted or untracked changes. "
            "Working tree must be 100% clean."
        )


ALLOWED_DEPLOY_BRANCHES = frozenset({"infra/staging-environment-bootstrap", "main"})


def verify_staging_branch_context(repo_root: Path) -> str:
    """Ensure deployment is executed from allowed staging or release branch."""
    res = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    branch = res.stdout.strip()
    if branch not in ALLOWED_DEPLOY_BRANCHES:
        raise RuntimeError(
            f"CRITICAL: Branch '{branch}' is not authorized for staging deployment. "
            f"Allowed branch(es): {sorted(ALLOWED_DEPLOY_BRANCHES)}"
        )
    return branch


def verify_candidate_sha_matches_head(repo_root: Path, requested_sha: str | None) -> str:
    """Ensure candidate SHA matches actual git HEAD exactly and is valid 40-char hex."""
    head_sha = get_current_git_head(repo_root)
    if not _HEX_40_RE.match(head_sha):
        raise ValueError(f"git HEAD SHA '{head_sha}' is not a valid 40-character hexadecimal string")

    if requested_sha and requested_sha.strip():
        req_clean = requested_sha.strip().lower()
        if not _HEX_40_RE.match(req_clean):
            raise ValueError(
                f"Requested candidate SHA '{requested_sha}' is not a valid 40-character hexadecimal string"
            )
        if req_clean != head_sha.lower():
            raise RuntimeError(
                f"Candidate SHA mismatch! Requested SHA '{req_clean}' does not match "
                f"actual git HEAD '{head_sha.lower()}'. Staging context must strictly match the tree at candidate SHA."
            )
    return head_sha


def get_current_git_head(repo_root: Path) -> str:
    """Retrieve full 40-character commit SHA of git HEAD."""
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def stage_docker_context(repo_root: Path, stage_dir: Path, candidate_sha: str) -> None:
    """Stage root Docker build context for the Space."""
    if stage_dir.exists():
        shutil.rmtree(stage_dir, onerror=_on_rm_error)
    stage_dir.mkdir(parents=True, exist_ok=True)

    print(f"Staging root Docker build context into {stage_dir} for {TARGET_SPACE}...")

    # 1) Space README (dedicated canonical Staging README — zero production fallback)
    staging_readme = repo_root / "README.staging.md"
    if not staging_readme.is_file():
        raise FileNotFoundError(
            "CRITICAL: Canonical Staging Space README 'README.staging.md' is missing. "
            "Refusing to package Staging Docker context without explicit staging documentation."
        )
    shutil.copy2(staging_readme, stage_dir / "README.md")

    # 2) Pinned DEPLOY_SHA
    (stage_dir / "DEPLOY_SHA").write_text(candidate_sha.strip() + "\n", encoding="utf-8")

    # 3) Root files
    for f in ["Dockerfile", ".dockerignore", "VERSION", "UI_BUILD_FINGERPRINT", "prompts.json", "compat.py", "alembic.ini"]:
        shutil.copy2(repo_root / f, stage_dir / f)

    # 4) Directories to copy
    dirs_to_copy = [
        "migrations", "hf-space", "agents", "prompts", "core_model", "core", "engine",
        "load_flow", "fault_analysis", "coordination", "relays", "contingency",
        "motor_starting", "network_solver", "services", "api", "utils", "ai_context_engine",
        "integrations", "ml", "curves", "visualization", "reporting", "digital_twin", "cad_bim", "scada",
        "security", "gis_integration", "adms_control", "contracts", "etap_integration",
        "scripts", "scada_model", "scada_protocols", "copilot", "config", "context_fabric", "data", "ui-dist",
        "templates", "autodesk_connector"
    ]

    _copy_ignore = shutil.ignore_patterns(
        "bin",
        "obj",
        "cad_bim_storage",
        "etap_exports",
        "skills",
        "dspy_copilot",
        "results",
        "*.db*",
        ".env*",
        "*.py[co]",
        "*.log",
        "__pycache__",
        ".pytest_cache",
        "DEPLOY_SHA",
    )
    for d in dirs_to_copy:
        src = repo_root / d
        dst = stage_dir / d
        if src.exists():
            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_copy_ignore)

    # Clean data databases
    data_dir = stage_dir / "data"
    if data_dir.exists():
        for db_file in data_dir.glob("*.db*"):
            db_file.unlink(missing_ok=True)

    # Clean sensitive patterns and byte-compiled files
    for p in stage_dir.rglob(".env*"):
        p.unlink(missing_ok=True)
    for p in stage_dir.rglob("*.pyc"):
        p.unlink(missing_ok=True)
    for p in stage_dir.rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)

    # Normalize line endings to LF across all text files (Gate 7-C parity).
    # BUG FIX: without this pass, worktree files carrying CRLF (Windows-origin
    # scripts such as *.ps1) were committed to the Staging Space with CRLF
    # blobs while the Production Space (deploy_to_hf_space.py) normalizes to
    # LF — the two Spaces then permanently failed the F-R7-3 content-parity
    # gate on every CRLF-origin file.
    for p in stage_dir.rglob("*"):
        if p.is_file() and not p.name.endswith(
            (".tgz", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".db")
        ):
            try:
                data = p.read_bytes()
                if b"\r\n" in data:
                    p.write_bytes(data.replace(b"\r\n", b"\n"))
            except Exception:
                pass

    # 5) Drift check against Dockerfile COPY instructions
    dockerfile_content = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    sources = set()
    for line in dockerfile_content.splitlines():
        line = line.strip()
        if not line.upper().startswith("COPY"):
            continue
        cleaned = re.sub(r"--\S+", "", line).split()
        if len(cleaned) >= 3:
            for src in cleaned[1:-1]:
                src = src.rstrip("/")
                if not src.startswith("/"):
                    sources.add(os.path.basename(src))

    exempt = {"requirements.hf.txt", "app.py", "ui-dist", "DEPLOY_SHA", "DEPLOY_SHA*"}
    missing = []
    for base in sorted(sources):
        clean_base = base.rstrip("*")
        if base in exempt or clean_base in exempt:
            continue
        if not (stage_dir / base).exists() and not (stage_dir / clean_base).exists():
            missing.append(base)

    if missing:
        raise RuntimeError(f"Drift check failed! Missing COPY sources in stage: {missing}")

    print(f"Drift check passed: verified all {len(sources)} Dockerfile COPY sources in stage.")


import tempfile


def _create_askpass_environment(token: str) -> tuple[Path, dict[str, str]]:
    """Create a temporary askpass script that returns credentials without exposing token in command line or remote URL."""
    temp_dir = Path(tempfile.mkdtemp(prefix="hf_askpass_"))
    py_script = temp_dir / "askpass.py"
    py_script.write_text(
        "import sys, os\n"
        "prompt = sys.argv[1].lower() if len(sys.argv) > 1 else ''\n"
        "if 'username' in prompt:\n"
        "    print('bazahmedux')\n"
        "else:\n"
        "    print(os.environ.get('__STAGING_HF_TOKEN__', ''))\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["__STAGING_HF_TOKEN__"] = token

    if sys.platform == "win32":
        bat_script = temp_dir / "askpass.bat"
        bat_script.write_text(f'@"{sys.executable}" "{py_script}" %*\n', encoding="utf-8")
        env["GIT_ASKPASS"] = str(bat_script)
    else:
        sh_script = temp_dir / "askpass.sh"
        sh_script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n', encoding="utf-8")
        sh_script.chmod(0o700)
        env["GIT_ASKPASS"] = str(sh_script)

    return temp_dir, env


def push_to_staging_space(repo_root: Path, stage_dir: Path, candidate_sha: str, token: str) -> None:
    """Clone, synchronize, commit, and push candidate release to Staging Space via secure GIT_ASKPASS."""
    clone_dir = repo_root / "scratch" / "hf_space_clone"
    if clone_dir.exists():
        shutil.rmtree(clone_dir, onerror=_on_rm_error)
    clone_dir.parent.mkdir(parents=True, exist_ok=True)

    clean_url = f"https://huggingface.co/spaces/{TARGET_SPACE}"
    print(f"Cloning {TARGET_SPACE} to clone directory using secure credential provider...")

    askpass_dir, git_env = _create_askpass_environment(token)
    try:
        res = subprocess.run(
            ["git", "clone", clean_url, str(clone_dir)],
            env=git_env,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            safe_err = res.stderr.replace(token, "[REDACTED]")
            raise RuntimeError(f"Git clone failed: {safe_err}")

        # Verify remote URL is strictly the staging space and contains NO embedded tokens
        remote_check = subprocess.run(
            ["git", "-C", str(clone_dir), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=True,
        )
        remote_url = remote_check.stdout.strip()
        if PROD_SPACE.lower() in remote_url.lower():
            raise RuntimeError(f"CRITICAL: Remote URL points to production Space! {remote_url}")
        if TARGET_SPACE.lower() not in remote_url.lower():
            raise RuntimeError(f"CRITICAL: Remote URL is not {TARGET_SPACE}! {remote_url}")
        if "@" in remote_url or token in remote_url:
            raise RuntimeError("CRITICAL: Remote URL contains embedded credentials! Must be clean.")

        # Mirror sync: purge old files and directories in clone_dir (except .git) so deleted/hashed bundles do not linger
        for existing in clone_dir.iterdir():
            if existing.name == ".git":
                continue
            if existing.is_dir():
                shutil.rmtree(existing, onerror=_on_rm_error)
            else:
                try:
                    existing.unlink()
                except Exception:
                    pass

        # Copy all staged files into clone_dir (except .git)
        for item in stage_dir.iterdir():
            dest = clone_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                shutil.copy2(item, dest)

        subprocess.run(["git", "-C", str(clone_dir), "config", "user.email", "staging-bot@ahmedetap.internal"], check=True)
        subprocess.run(["git", "-C", str(clone_dir), "config", "user.name", "AhmedETAP Staging Release Bot"], check=True)
        subprocess.run(["git", "-C", str(clone_dir), "add", "-A"], check=True)

        status = subprocess.run(["git", "-C", str(clone_dir), "status", "--porcelain"], capture_output=True, text=True, check=True)
        if not status.stdout.strip():
            print(f"Space {TARGET_SPACE} is already synchronized with candidate {candidate_sha[:10]}.")
            return

        commit_msg = f"deploy(staging): candidate release {candidate_sha}"
        subprocess.run(["git", "-C", str(clone_dir), "commit", "-m", commit_msg], check=True)

        verify_target_space(TARGET_SPACE)
        print(f"Pushing candidate release {candidate_sha[:10]} to dedicated Space {TARGET_SPACE}...")
        push_res = subprocess.run(
            ["git", "-C", str(clone_dir), "push", "origin", "main"],
            env=git_env,
            capture_output=True,
            text=True,
        )
        if push_res.returncode != 0:
            safe_err = push_res.stderr.replace(token, "[REDACTED]")
            raise RuntimeError(f"Git push failed: {safe_err}")

        print(f"SUCCESS: Candidate release {candidate_sha[:10]} deployed to {TARGET_SPACE}!")
    finally:
        if askpass_dir.exists():
            shutil.rmtree(askpass_dir, onerror=_on_rm_error)
        if clone_dir.exists():
            shutil.rmtree(clone_dir, onerror=_on_rm_error)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage and deploy candidate release to Staging Hugging Face Space")
    parser.add_argument("--sha", default=None, help="Explicit candidate commit SHA (defaults to git rev-parse HEAD)")
    parser.add_argument("--dry-run", action="store_true", help="Stage build context and verify drift without pushing")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow uncommitted changes in dry-run mode")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent

    # Enforce staging guards
    if not (args.dry_run and args.allow_dirty):
        verify_clean_working_tree(repo_root)

    verify_staging_branch_context(repo_root)
    candidate_sha = verify_candidate_sha_matches_head(repo_root, args.sha)

    if not os.getenv("PYTEST_CURRENT_TEST"):
        try:
            from dotenv import load_dotenv

            load_dotenv(repo_root / ".env")
            load_dotenv(repo_root / ".env.staging")
        except ImportError:
            pass

    token = os.environ.get("STAGING_HF_TOKEN", "").strip() or os.environ.get("HF_TOKEN", "").strip()
    if not token and not args.dry_run:
        sys.stderr.write("::error::Missing STAGING_HF_TOKEN or HF_TOKEN environment variable.\n")
        return 1

    stage_dir = repo_root / "scratch" / "hf_stage_context"
    try:
        stage_docker_context(repo_root, stage_dir, candidate_sha)
        if not args.dry_run:
            push_to_staging_space(repo_root, stage_dir, candidate_sha, token)
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, onerror=_on_rm_error)

    return 0


if __name__ == "__main__":
    sys.exit(main())
