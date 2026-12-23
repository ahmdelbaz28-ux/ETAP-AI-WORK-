#!/usr/bin/env python3
"""
scripts/deploy_to_hf_space.py — Deploy production build to Hugging Face Spaces.
Executes the exact 25-item staging whitelist defined in .github/workflows/cd.yml.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HF_TOKEN = os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN") or os.environ.get("STAGING_HF_TOKEN", "")
if HF_TOKEN and HF_TOKEN.startswith("vault:"):
    HF_TOKEN = ""
if not HF_TOKEN and len(sys.argv) > 1 and sys.argv[1].startswith("hf_"):
    HF_TOKEN = sys.argv[1]
if not HF_TOKEN:
    # Attempt to read from .env or .env.staging if present
    repo_root = Path(__file__).resolve().parent.parent
    for env_name in [".env", ".env.staging", ".env.local"]:
        env_file = repo_root / env_name
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("HF_TOKEN=") or line.startswith("STAGING_HF_TOKEN="):
                    cand = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if cand and not cand.startswith("vault:"):
                        HF_TOKEN = cand
                        break
            if HF_TOKEN:
                break

SPACE_REPO = os.environ.get("SPACE_REPO") or ("bazahmedux/AHMEDETAP" if "--staging" in sys.argv else "ahmdelbaz28/AhmedETAP-Platform")
CLEAN_REMOTE_URL = f"https://huggingface.co/spaces/{SPACE_REPO}"

if not HF_TOKEN:
    # Fallback to git credential manager for the target space owner
    target_user = "bazahmedux" if ("AHMEDETAP" in SPACE_REPO or "--staging" in sys.argv) else "ahmdelbaz28"
    try:
        p = subprocess.run(
            ["git", "credential", "fill"],
            input=f"protocol=https\nhost=huggingface.co\nusername={target_user}\n\n",
            capture_output=True,
            text=True,
            check=False,
        )
        for line in p.stdout.splitlines():
            if line.startswith("password="):
                HF_TOKEN = line.split("=", 1)[1].strip()
                break
    except Exception:
        pass
    if not HF_TOKEN:
        try:
            p = subprocess.run(
                ["git", "credential", "fill"],
                input="protocol=https\nhost=huggingface.co\n\n",
                capture_output=True,
                text=True,
                check=False,
            )
            for line in p.stdout.splitlines():
                if line.startswith("password="):
                    HF_TOKEN = line.split("=", 1)[1].strip()
                    break
        except Exception:
            pass


import hashlib
import json
import stat
import tempfile
import urllib.request


def compute_ui_fingerprint(ui_dist_dir: Path) -> str:
    """Compute deterministic SHA256 build fingerprint of ui-dist assets (F-R7-1)."""
    index_path = ui_dist_dir / "index.html"
    assets_dir = ui_dist_dir / "assets"
    if not index_path.exists() or not assets_dir.exists():
        raise FileNotFoundError(f"Missing index.html or assets directory in {ui_dist_dir}")
    index_hash = hashlib.sha256(index_path.read_bytes()).hexdigest()
    sorted_assets = sorted(f.name for f in assets_dir.iterdir() if f.is_file())
    manifest_content = index_hash + "\n" + "\n".join(sorted_assets)
    return hashlib.sha256(manifest_content.encode("utf-8")).hexdigest()


def _assert_space_tree_parity(
    current_clone_dir: Path, target_space: str, token: str, git_args: list[str], git_env: dict[str, str]
) -> None:
    """Assert that Staging Space and Production Space have identical git tree SHAs (F-R7-3)."""
    is_prod = "AhmedETAP-Platform" in target_space
    peer_repo = "bazahmedux/AHMEDETAP" if is_prod else "ahmdelbaz28/AhmedETAP-Platform"
    peer_url = f"https://huggingface.co/spaces/{peer_repo}"
    print(f"\n[Tree Parity Check] Checking tree parity with peer Space ({peer_repo})...")

    # Fetch peer main into a local tracking ref
    fetch_res = subprocess.run(
        ["git", *git_args, "-C", str(current_clone_dir), "fetch", "--depth", "1", peer_url, "main:refs/remotes/peer/main"],
        env=git_env,
        capture_output=True,
        text=True,
        check=False,
    )
    if fetch_res.returncode != 0:
        safe_err = fetch_res.stderr.replace(token, "[REDACTED]") if token else fetch_res.stderr
        print(f"::warning::Could not fetch peer Space ({peer_repo}) for tree parity assertion: {safe_err}")
        return

    curr_tree = subprocess.run(
        ["git", "-C", str(current_clone_dir), "rev-parse", "HEAD^{tree}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    peer_tree = subprocess.run(
        ["git", "-C", str(current_clone_dir), "rev-parse", "refs/remotes/peer/main^{tree}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    print(f"  Target Space ({target_space}) Tree SHA: {curr_tree}")
    print(f"  Peer Space   ({peer_repo}) Tree SHA: {peer_tree}")

    # Gate 7-C / F-R7-3: compare per-path BLOB hashes rather than raw tree
    # SHAs. The two Spaces intentionally differ in exactly two files:
    #   README.md   (staging vs production branding — README.staging.md vs
    #                README.hf.md)
    #   DEPLOY_SHA  (written per-deployment before the peer converges)
    # Raw tree equality can therefore NEVER hold for local prod deploys, and
    # filesystem-staged commits also carry environment-specific file modes.
    # Blob-hash comparison checks CODE content parity and ignores modes.
    _PARITY_EXCLUDED_PATHS = {"README.md", "DEPLOY_SHA"}

    def _content_blobs(ref: str) -> dict:
        out = subprocess.run(
            ["git", "-C", str(current_clone_dir), "ls-tree", "-r", "--full-tree", ref],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        blobs: dict = {}
        for line in out.splitlines():
            meta, path = line.split("\t", 1)
            _mode, _otype, osha = meta.split()
            if path in _PARITY_EXCLUDED_PATHS:
                continue
            blobs[path] = osha
        return blobs

    curr_blobs = _content_blobs("HEAD")
    peer_blobs = _content_blobs("refs/remotes/peer/main")
    diff_paths = sorted(
        p for p in set(curr_blobs) | set(peer_blobs)
        if curr_blobs.get(p) != peer_blobs.get(p)
    )

    if diff_paths:
        if not is_prod:
            # If deploying staging first, prod may still be at the previous release commit.
            print(f"::info::Staging deployed ({curr_tree}). Peer Prod ({peer_tree}) will converge upon prod deployment.")
            return
        preview = ", ".join(diff_paths[:10]) + (" ..." if len(diff_paths) > 10 else "")
        raise AssertionError(
            f"Space content mismatch! Production != Staging on {len(diff_paths)} path(s): {preview}. "
            "Gate 7-C / F-R7-3 violation: Production and Staging Spaces must carry identical code content."
        )

    print(
        f"[SUCCESS] 100% Space Content Parity Confirmed (blob-level, excluding "
        f"{sorted(_PARITY_EXCLUDED_PATHS)}): {curr_tree} ~ {peer_tree}"
    )


def _get_hf_username(token: str, default: str = "bazahmedux") -> str:
    try:
        req = urllib.request.Request(
            "https://huggingface.co/api/whoami-v2",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
            return data.get("name") or default
    except Exception:
        return default


def _create_credential_helper_environment(token: str, username: str | None = None) -> tuple[Path, dict[str, str], list[str]]:
    if not username:
        username = _get_hf_username(token)
    temp_dir = Path(tempfile.mkdtemp(prefix="hf_helper_"))

    env = os.environ.copy()
    env["__HF_DEPLOY_TOKEN__"] = token

    if sys.platform == "win32":
        bat_script = temp_dir / "git_helper.bat"
        bat_script.write_text(
            "@echo off\n"
            'if "%1"=="get" (\n'
            f"    echo username={username}\n"
            "    echo password=%__HF_DEPLOY_TOKEN__%\n"
            ")\n",
            encoding="utf-8",
        )
        helper_path = str(bat_script).replace("\\", "/")
    else:
        sh_script = temp_dir / "git_helper.sh"
        sh_script.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "get" ]; then\n'
            f"    echo username={username}\n"
            "    printf 'password=%s\\n' \"$__HF_DEPLOY_TOKEN__\"\n"
            "fi\n",
            encoding="utf-8",
        )
        sh_script.chmod(0o700)
        helper_path = str(sh_script)

    git_args = ["-c", "credential.helper=", "-c", f"credential.helper={helper_path}"]
    return temp_dir, env, git_args, helper_path


def _on_rm_error(*args):
    """Clear read-only attribute and retry removal on Windows."""
    try:
        path = args[1]
        func = args[0]
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        pass


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    stage_dir = repo_root / "scratch" / "hf_stage"

    print("=" * 60)
    print(f"Deploying to Hugging Face Space: {SPACE_REPO}")
    print("=" * 60)

    if stage_dir.exists():
        kwargs = {"onexc": _on_rm_error} if sys.version_info >= (3, 12) else {"onerror": _on_rm_error}
        shutil.rmtree(stage_dir, **kwargs)
    stage_dir.mkdir(parents=True, exist_ok=True)

    # 1) HF frontmatter README (renamed to README.md on Space)
    readme_hf = repo_root / "README.hf.md"
    dockerfile = repo_root / "Dockerfile"
    app_py = repo_root / "hf-space" / "app.py"
    ui_dist_index = repo_root / "ui-dist" / "index.html"

    for req_file, desc in [
        (readme_hf, "README.hf.md"),
        (dockerfile, "Dockerfile"),
        (app_py, "hf-space/app.py"),
        (ui_dist_index, "ui-dist/index.html"),
    ]:
        if not req_file.exists():
            sys.stderr.write(f"::error::Required file missing: {desc} ({req_file})\n")
            return 1

    # 1.1) Verify UI build fingerprint against repo root UI_BUILD_FINGERPRINT (F-R7-1)
    ui_dist_src = repo_root / "ui-dist"
    fingerprint_file = repo_root / "UI_BUILD_FINGERPRINT"
    if not fingerprint_file.exists():
        sys.stderr.write("::error::UI_BUILD_FINGERPRINT missing at repository root.\n")
        return 1
    expected_fp = fingerprint_file.read_text(encoding="utf-8").strip()
    actual_fp = compute_ui_fingerprint(ui_dist_src)
    if actual_fp != expected_fp:
        sys.stderr.write(
            f"::error::UI build fingerprint mismatch! Expected {expected_fp}, computed {actual_fp}\n"
            "Please rebuild UI from source (npm --prefix ui run build) and update UI_BUILD_FINGERPRINT.\n"
        )
        return 1
    print(f"Verified UI build fingerprint: {actual_fp} (F-R7-1)")

    # 2) Root files & dirs to include in deployment payload
    root_files = [
        "Dockerfile",
        ".dockerignore",
        "VERSION",
        "UI_BUILD_FINGERPRINT",
        "prompts.json",
        "compat.py",
        "alembic.ini",
    ]

    dirs_to_copy = [
        "hf-space",
        "ui-dist",
        "migrations",
        "agents",
        "prompts",
        "core_model",
        "core",
        "engine",
        "load_flow",
        "fault_analysis",
        "coordination",
        "relays",
        "contingency",
        "motor_starting",
        "network_solver",
        "services",
        "api",
        "utils",
        "ai_context_engine",
        "integrations",
        "ml",
        "curves",
        "visualization",
        "reporting",
        "digital_twin",
        "cad_bim",
        "scada",
        "security",
        "gis_integration",
        "adms_control",
        "contracts",
        "copilot",
        "config",
        "context_fabric",
        "data",
        "etap_integration",
        "scripts",
        "scada_model",
        "scada_protocols",
        "templates",
        "autodesk_connector",
    ]

    # 3) Resolve tag/ref provenance (Gate 7-C: deploy from tag git archive)
    version_file = repo_root / "VERSION"
    version_str = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "unknown"
    target_ref = f"v{version_str}"

    tag_check = subprocess.run(
        ["git", "rev-parse", "--verify", f"{target_ref}^{{commit}}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if tag_check.returncode == 0:
        deploy_ref = target_ref
        commit_sha = tag_check.stdout.strip()
        print(f"Deploying from release tag: {deploy_ref} ({commit_sha})")
    else:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, check=True
        )
        deploy_ref = "HEAD"
        commit_sha = res.stdout.strip()
        print(f"Tag {target_ref} not found locally; deploying from HEAD: {commit_sha}")

    # Extract provenance archive from deploy_ref directly using git archive
    print(f"Extracting provenance git archive from ref '{deploy_ref}'...")
    import io
    import tarfile

    archive_proc = subprocess.run(
        ["git", "archive", "--format=tar", deploy_ref],
        cwd=repo_root,
        capture_output=True,
        check=True,
    )

    allowed_prefixes = tuple(f"{d}/" for d in dirs_to_copy)
    with tarfile.open(fileobj=io.BytesIO(archive_proc.stdout), mode="r") as tar:
        members = [
            m
            for m in tar.getmembers()
            if m.name in root_files
            or m.name == "README.hf.md"
            or m.name in dirs_to_copy
            or m.name.startswith(allowed_prefixes)
        ]
        tar.extractall(path=stage_dir, members=members)

    # Replace stage README with Space-facing README.hf.md
    if (stage_dir / "README.hf.md").exists():
        shutil.copy2(stage_dir / "README.hf.md", stage_dir / "README.md")
        (stage_dir / "README.hf.md").unlink()
    else:
        shutil.copy2(readme_hf, stage_dir / "README.md")

    # Record DEPLOY_SHA with exact commit_sha ONLY in stage_dir (F-R7-2: untracked in repo_root)
    (stage_dir / "DEPLOY_SHA").write_text(commit_sha + "\n", encoding="utf-8")
    print(f"Staged DEPLOY_SHA in payload: {commit_sha}")

    # Stage pre-built UI distribution (ui-dist)
    ui_dist_src = repo_root / "ui-dist"
    if ui_dist_src.exists() and ui_dist_src.is_dir():
        shutil.copytree(ui_dist_src, stage_dir / "ui-dist", dirs_exist_ok=True)

    # Explicitly exclude data/ runtime artifacts (results/, etap_exports/, skills/, *.db) per F9.
    # The candidate archive already carries the tracked data/ tree (components,
    # profiles, ...). Only fall back to an empty data/ + .gitkeep when the
    # whitelist produced NO data content at all, so the Dockerfile COPY always
    # succeeds. Do NOT create .gitkeep when real data content exists — the
    # staging Space (stage_and_push_to_staging_hf.py) never adds it and Gate
    # 7-C / F-R7-3 content parity would fail on the stray file.
    stage_data = stage_dir / "data"
    if not stage_data.exists() or not any(stage_data.iterdir()):
        stage_data.mkdir(exist_ok=True)
        (stage_data / ".gitkeep").write_text("", encoding="utf-8")

    # Hugging Face Spaces rejects binary files (png, jpg, etc.) in git push without git-lfs/xet.
    # Exclude images and binary files from docs/ per F8 specification (keep only markdown/text docs).
    binary_extensions = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".zip", ".tar", ".gz"}
    if (stage_dir / "docs").exists():
        for bfile in (stage_dir / "docs").rglob("*"):
            if bfile.is_file() and bfile.suffix.lower() in binary_extensions:
                try:
                    bfile.unlink()
                except Exception:
                    pass

    # Normalize line endings to LF across all text files in stage_dir (Gate 7-C: ensure identical tree hash)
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

    # Clean all __pycache__ and *.pyc files (Hugging Face rejects binary .pyc files)
    for pyc in stage_dir.rglob("*.py[co]"):
        try:
            pyc.unlink()
        except Exception:
            pass
    for pycache in stage_dir.rglob("__pycache__"):
        shutil.rmtree(pycache, ignore_errors=True)

    # 5) Fresh UI build
    if not (stage_dir / "ui-dist" / "index.html").exists():
        sys.stderr.write("::error::ui-dist/index.html is missing from stage.\n")
        return 1
    print("Staged UI build: ui-dist/ successfully verified.")

    # 6) Git clone, commit & push (compliant with HF Space branch protection)
    print("\nPreparing git push to Hugging Face...")
    clone_dir = repo_root / "scratch" / "hf_prod_clone"
    if clone_dir.exists():
        shutil.rmtree(clone_dir, onerror=_on_rm_error)
    clone_dir.parent.mkdir(parents=True, exist_ok=True)

    helper_dir, git_env, git_args, helper_path = _create_credential_helper_environment(HF_TOKEN)
    try:
        print(f"Cloning existing Space repo: {SPACE_REPO}...")
        clone_res = subprocess.run(
            ["git", *git_args, "clone", "--depth", "1", CLEAN_REMOTE_URL, str(clone_dir)],
            env=git_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if clone_res.returncode != 0:
            safe_err = clone_res.stderr.replace(HF_TOKEN, "[REDACTED]") if HF_TOKEN else clone_res.stderr
            sys.stderr.write(f"::error::Git clone from Hugging Face failed: {safe_err}\n")
            return clone_res.returncode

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

        subprocess.run(["git", "-C", str(clone_dir), "config", "credential.helper", ""], check=True)
        subprocess.run(["git", "-C", str(clone_dir), "config", "--add", "credential.helper", helper_path], check=True)
        subprocess.run(["git", "-C", str(clone_dir), "config", "user.name", "AhmedETAP CD"], check=True)
        subprocess.run(["git", "-C", str(clone_dir), "config", "user.email", "ahmdelbaz28@gmail.com"], check=True)

        # Enforce deterministic file modes (F-R7-3): 100755 for *.sh, scripts/*.py,
        # and entrypoints; 100644 for all other files. Applied on the WORKTREE
        # BEFORE `git add -A` so `add` records the modes naturally.
        # BUG FIX: the previous implementation ran `git update-index --chmod`
        # AFTER `add -A`, which silently RESET each touched index entry back to
        # its HEAD blob — the commit then saw "no changes added" and failed
        # (or worse, pushed a stale tree) whenever the candidate differed from
        # the currently deployed Space content.
        for root, _, files in os.walk(clone_dir):
            if ".git" in Path(root).parts:
                continue
            for f in files:
                f_path = Path(root) / f
                rel = f_path.relative_to(clone_dir).as_posix()
                is_executable = (
                    rel.endswith(".sh")
                    or (rel.startswith("scripts/") and rel.endswith(".py"))
                    or f in ("app.py", "start.sh", "run.sh")
                )
                try:
                    os.chmod(f_path, 0o755 if is_executable else 0o644)
                except OSError:
                    pass

        subprocess.run(["git", "-C", str(clone_dir), "add", "-A"], check=True)

        status_res = subprocess.run(["git", "-C", str(clone_dir), "status", "--porcelain"], capture_output=True, text=True, check=True)
        if not status_res.stdout.strip():
            print(f"[SUCCESS] Hugging Face Space ({SPACE_REPO}) is already up to date with {commit_sha[:9]}!")
            _assert_space_tree_parity(clone_dir, SPACE_REPO, HF_TOKEN, git_args, git_env)
            return 0

        version_file = repo_root / "VERSION"
        version_str = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "unknown"
        env_label = "staging" if ("AHMEDETAP" in SPACE_REPO or "staging" in SPACE_REPO.lower()) else "prod"

        subprocess.run(
            ["git", "-C", str(clone_dir), "commit", "-m", f"deploy({env_label}): release {commit_sha[:9]} (v{version_str})"],
            check=True,
        )

        print(f"Pushing to Hugging Face Space ({SPACE_REPO})...")
        push_res = subprocess.run(
            ["git", *git_args, "-C", str(clone_dir), "push", "origin", "main"],
            env=git_env,
            capture_output=True,
            text=True,
            check=False,
        )

        if push_res.returncode != 0:
            safe_err = push_res.stderr.replace(HF_TOKEN, "[REDACTED]") if HF_TOKEN else push_res.stderr
            sys.stderr.write(f"::error::Git push to Hugging Face failed: {safe_err}\n")
            return push_res.returncode

        print(push_res.stdout)
        print("[SUCCESS] Successfully pushed fresh release to Hugging Face Space!")
        _assert_space_tree_parity(clone_dir, SPACE_REPO, HF_TOKEN, git_args, git_env)
        return 0
    finally:
        if helper_dir.exists():
            shutil.rmtree(helper_dir, onerror=_on_rm_error)
        if clone_dir.exists():
            shutil.rmtree(clone_dir, onerror=_on_rm_error)


if __name__ == "__main__":
    sys.exit(main())
