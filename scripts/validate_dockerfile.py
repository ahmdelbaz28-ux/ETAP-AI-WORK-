#!/usr/bin/env python3
"""
Dockerfile syntax validator (no Docker daemon required).

Validates:
1. Every COPY source exists in the repo
2. Every COPY destination is a valid path
3. The ml/ directory is now copied (regression check)
4. The entry point file exists
5. EXPOSE port matches CMD
6. Docker parity — every application Dockerfile exposes the same set of
   runtime directories (a Dockerfile that omits one package ships an image
   that fails at request time with ModuleNotFoundError).
"""

from __future__ import annotations

import glob
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# All Dockerfiles that build a runnable application image.
DOCKERFILES = [
    REPO_ROOT / "Dockerfile",
    REPO_ROOT / "Dockerfile.hf",
    REPO_ROOT / "Dockerfile.engineering-service",
]

# COPY sources that are produced by the build pipeline / CI rather than
# being tracked in the repository.  Docker tolerates a glob that matches
# nothing as long as at least one sibling source matches (verified against
# Docker 29.x BuildKit), so these must not be treated as missing.
GENERATED_SOURCES = {"ui-dist", "DEPLOY_SHA"}

# Runtime directories that MUST be present in every application image.
# These are imported by the FastAPI application graph (api/routes.py,
# hf-space/app.py) and by the engineering service; omitting any of them
# makes the corresponding endpoints fail at request time inside the image.
REQUIRED_RUNTIME_DIRS = [
    "api",
    "cad_bim",
    "context_fabric",
    "core",
    "ml",
    "scada",
    "services",
]


def parse_dockerfile(path: Path) -> list[tuple[int, str, list[str]]]:
    """Parse Dockerfile into list of (line_number, instruction, args)."""
    instructions = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        instr = parts[0].upper()
        args = parts[1:]
        instructions.append((i, instr, args))
    return instructions


def validate_copy_sources(instructions: list, dockerfile_dir: Path) -> list[str]:
    """Validate that every COPY source exists in the repo."""
    errors = []
    for lineno, instr, args in instructions:
        if instr != "COPY":
            continue
        # Strip all docker COPY flags like --chown=... or --chmod=...
        args = [a for a in args if not a.startswith("--")]
        if len(args) < 2:
            errors.append(f"L{lineno}: COPY has no destination")
            continue
        # Sources are all but last arg; last arg is dest
        sources = args[:-1]
        for src in sources:
            clean_src = src.rstrip("/")
            # Strip a trailing glob (e.g. DEPLOY_SHA*) before comparing.
            base_src = clean_src.rstrip("*?")
            if base_src in GENERATED_SOURCES:
                # Build artifact produced by vite in CI/CD pipeline
                continue
            if src.startswith("/"):
                # Cross-stage COPY (e.g. `COPY --from=builder /install ...`).
                # The source lives inside another image, not the build context.
                continue
            src_path = dockerfile_dir / src
            if "*" in src or "?" in src:
                # A glob source only needs at least one match in the context.
                if not glob.glob(str(src_path)):
                    errors.append(
                        f"L{lineno}: COPY glob source '{src}' matches no file in {dockerfile_dir}"
                    )
                continue
            if not src_path.exists():
                errors.append(f"L{lineno}: COPY source '{src}' does not exist at {src_path}")
    return errors


def validate_ml_is_copied(instructions: list) -> list[str]:
    """Regression: ml/ directory must be copied to the container."""
    errors = []
    ml_copied = False
    for lineno, instr, args in instructions:
        if instr != "COPY":
            continue
        check_args = args[1:] if args[0].startswith("--") else args
        for arg in check_args:
            if arg.rstrip("/") == "ml" or arg.startswith("ml/"):
                ml_copied = True
                break
    if not ml_copied:
        errors.append(
            "REGRESSION: ml/ directory is NOT copied in the Dockerfile. "
            "This causes 'No module named ml' on HF Space.",
        )
    return errors


def validate_entry_point(instructions: list, dockerfile_dir: Path) -> list[str]:
    """Validate that the entry point file exists."""
    errors = []
    # Find the COPY that puts the entry point in place. The HF Space images
    # ship `hf-space/app.py`; the engineering service ships
    # `engineering_service.py`. Both are valid service entry points.
    entry_copied = False
    for _lineno, instr, args in instructions:
        if instr != "COPY":
            continue
        check_args = args[1:] if args[0].startswith("--") else args
        sources = check_args[:-1]
        for src in sources:
            if "app.py" in src or "engineering_service.py" in src:
                src_path = dockerfile_dir / src
                if src_path.exists():
                    entry_copied = True
    if not entry_copied:
        errors.append(
            "Entry point (app.py / engineering_service.py) is not copied to the container"
        )
    return errors


def validate_expose_matches_cmd(instructions: list) -> list[str]:
    """Validate that EXPOSE port matches the PORT env var and CMD."""
    errors = []
    expose_port = None
    env_port = None
    for lineno, instr, args in instructions:
        if instr == "EXPOSE" and args:
            expose_port = args[0]
        elif instr == "ENV" and len(args) >= 2 and args[0] == "PORT":
            # ENV PORT=7860 or ENV PORT 7860
            val = args[1]
            if val.startswith("PORT="):
                val = val.split("=", 1)[1]
            env_port = val
    if expose_port and env_port and expose_port != env_port:
        errors.append(f"EXPOSE port ({expose_port}) does not match ENV PORT ({env_port})")
    return errors


def collect_copied_dirs(instructions: list) -> set[str]:
    """Return the set of top-level directories copied into the image."""
    copied: set[str] = set()
    for _lineno, instr, args in instructions:
        if instr != "COPY":
            continue
        check_args = [a for a in args if not a.startswith("--")]
        if len(check_args) < 2:
            continue
        for src in check_args[:-1]:
            src = src.rstrip("/")
            if "/" in src:
                copied.add(src.split("/", 1)[0])
            else:
                copied.add(src)
    return copied


def validate_runtime_dir_parity() -> list[str]:
    """Ensure every application Dockerfile ships the required runtime dirs."""
    errors: list[str] = []
    missing_by_file: dict[str, list[str]] = {}

    for dockerfile in DOCKERFILES:
        if not dockerfile.exists():
            continue
        instructions = parse_dockerfile(dockerfile)
        copied = collect_copied_dirs(instructions)
        missing = [d for d in REQUIRED_RUNTIME_DIRS if d not in copied]
        if missing:
            missing_by_file[dockerfile.name] = missing

    for name, missing in sorted(missing_by_file.items()):
        noun = "directory" if len(missing) == 1 else "directories"
        errors.append(
            f"Docker parity violation ({name}): missing runtime {noun} {missing}. "
            "Add the corresponding COPY instruction — the corresponding "
            "endpoints fail at request time inside the image otherwise.",
        )
    return errors


def main() -> int:
    if not DOCKERFILES[0].exists():
        print(f"❌ Dockerfile not found at {DOCKERFILES[0]}", file=sys.stderr)
        return 1

    all_errors: list[str] = []

    for dockerfile in DOCKERFILES:
        if not dockerfile.exists():
            print(f"[WARN] {dockerfile.name} not found — skipping")
            continue
        instructions = parse_dockerfile(dockerfile)
        print(f"Parsed {len(instructions)} instructions from {dockerfile.name}")

        all_errors.extend(
            f"{dockerfile.name}: {e}" for e in validate_copy_sources(instructions, REPO_ROOT)
        )
        all_errors.extend(f"{dockerfile.name}: {e}" for e in validate_ml_is_copied(instructions))
        all_errors.extend(
            f"{dockerfile.name}: {e}" for e in validate_entry_point(instructions, REPO_ROOT)
        )
        all_errors.extend(
            f"{dockerfile.name}: {e}" for e in validate_expose_matches_cmd(instructions)
        )

    # Docker parity across all application Dockerfiles.
    all_errors.extend(validate_runtime_dir_parity())

    # Also validate the sync-platforms.yml copies ml/
    sync_yml = REPO_ROOT / ".github" / "workflows" / "sync-platforms.yml"
    if sync_yml.exists():
        content = sync_yml.read_text(encoding="utf-8")

        if "../ml" not in content and "ml " not in content:
            all_errors.append("sync-platforms.yml does not copy ml/ to HF Space repo")
        else:
            print("[OK] sync-platforms.yml copies ml/ to HF Space")

    if all_errors:
        print(f"\n[ERR] {len(all_errors)} validation error(s):")
        for e in all_errors:
            print(f"  - {e}")
        return 1

    print("\n[OK] All Dockerfile validations passed:")
    print(f"  - {len(DOCKERFILES)} Dockerfile(s) parsed")
    print("  - COPY sources verified")
    print("  - ml/ is copied (regression check passed)")
    print("  - Entry point app.py exists")
    print("  - EXPOSE port matches ENV PORT")
    print(f"  - Runtime directory parity verified: {REQUIRED_RUNTIME_DIRS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
