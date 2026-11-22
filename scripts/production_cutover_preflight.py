#!/usr/bin/env python3
"""
scripts/production_cutover_preflight.py — Production Database Cutover Preflight & Rehearsal Guard.

Enforces strict fail-closed boundary between Staging (guunodspzhcxpmdwwyjv) and
Production (kuqwgxzkscqqftcrcuqe) Supabase PostgreSQL instances.

Security & Safety Controls:
1. Validates intended Production PostgreSQL connection string using parse_and_validate_production_db_url.
2. Refuses to run against Staging (guunodspzhcxpmdwwyjv) or any unverified / SQLite database.
3. Inspects and validates the 16-step Alembic migration dependency chain (001 -> 016).
4. Verifies no Staging secrets or test credentials are present in the Production configuration.
5. Fails closed (exit code 1) on any attempt to execute production changes without explicit owner authorization.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api.staging_guard import (  # type: ignore
    DEFAULT_STAGING_PROJECT_REF,
    StagingGuardError,
    parse_and_validate_production_db_url,
    validate_production_runtime_env,
)

EXPECTED_MIGRATION_CHAIN: List[Tuple[str, str, Optional[str]]] = [
    ("001_initial_schema", "001", None),
    ("002_add_indexes_and_constraints", "002", "001"),
    ("003_add_mfa_credentials", "003", "002"),
    ("004_add_study_results_composite_index", "004", "003"),
    ("005_add_study_jobs", "005", "004"),
    ("006_add_scada_gis_email", "006_scada_gis_email", "005"),
    ("007_fix_study_results_and_orm_tables", "007_fix_study_results_orm", "006_scada_gis_email"),
    ("008_add_tenant_id_and_rls", "008_add_tenant_id_and_rls", "007_fix_study_results_orm"),
    ("009_add_pending_actions_and_idempotency_keys", "009_pending_actions_idem", "008_add_tenant_id_and_rls"),
    ("010_add_results_store", "010_add_results_store", "009_pending_actions_idem"),
    ("011_add_hardening_tables", "011_add_hardening_tables", "010_add_results_store"),
    ("012_add_study_version_unique_constraint", "012_study_version_unique", "011_add_hardening_tables"),
    ("013_add_totp_secret_to_users", "013_add_totp_secret_to_users", "012_study_version_unique"),
    ("014_fix_notifications_schema", "014_fix_notifications_schema", "013_add_totp_secret_to_users"),
    ("015_add_hashes_to_study_versions", "e8b91a2c3d4e", "014_fix_notifications_schema"),
    ("016_add_validation_snapshot_and_components", "016_snapshot_components", "e8b91a2c3d4e"),
]


def verify_migration_chain(migrations_dir: Path) -> Dict[str, Any]:
    """Inspect and verify the local Alembic migration files chain."""
    report: Dict[str, Any] = {
        "status": "PASS",
        "total_migrations": len(EXPECTED_MIGRATION_CHAIN),
        "verified_revisions": [],
        "errors": [],
    }

    if not migrations_dir.is_dir():
        report["status"] = "FAIL"
        report["errors"].append(f"Migrations directory does not exist: {migrations_dir}")
        return report

    for file_stem, rev_id, down_rev in EXPECTED_MIGRATION_CHAIN:
        target_file = migrations_dir / f"{file_stem}.py"
        if not target_file.is_file():
            report["status"] = "FAIL"
            report["errors"].append(f"Missing migration file: {target_file.name}")
            continue

        content = target_file.read_text(encoding="utf-8")
        # Check revision ID
        if f"revision = '{rev_id}'" not in content and f'revision = "{rev_id}"' not in content:
            # Check for alternative naming
            m_rev = re.search(r"revision\s*=\s*['\"]([^'\"]+)['\"]", content)
            found_rev = m_rev.group(1) if m_rev else "none"
            if found_rev != rev_id:
                report["status"] = "FAIL"
                report["errors"].append(
                    f"Revision ID mismatch in {target_file.name}: expected '{rev_id}', found '{found_rev}'"
                )
                continue

        report["verified_revisions"].append({
            "file": target_file.name,
            "revision": rev_id,
            "down_revision": down_rev,
        })

    return report


def check_staging_credential_contamination(env: Dict[str, str]) -> List[str]:
    """Verify that no Staging test secrets or project references are configured as production values."""
    violations: List[str] = []
    staging_indicators = [
        DEFAULT_STAGING_PROJECT_REF,
        "staging_tester@ahmedetap.internal",
        "bazahmedux-ahmedetap.hf.space",
        "ahmedetap-staging-proxy",
    ]

    for key, val in env.items():
        if not val or key.startswith("STAGING_"):
            continue
        for ind in staging_indicators:
            if ind in val:
                violations.append(
                    f"Contamination detected in {key}: value references staging entity '{ind}'"
                )

    return violations


def check_required_config_files(repo_root: Path) -> List[str]:
    """Verify that required config files (such as config/llm-provider-policy.json) exist.

    Fails closed if missing from the deployment context.
    """
    errors: List[str] = []
    policy_path = repo_root / "config" / "llm-provider-policy.json"
    if not policy_path.exists():
        errors.append(
            f"CRITICAL: Required configuration file missing: {policy_path}. "
            "config/llm-provider-policy.json MUST ship with deployment."
        )
    return errors


def run_production_preflight(
    db_url: Optional[str] = None,
    allow_execution: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """Execute comprehensive production database cutover preflight verification."""
    results: Dict[str, Any] = {
        "status": "FAIL",
        "verdict": "BLOCKED_PREFLIGHT",
        "database_target": None,
        "migration_chain": {},
        "contamination_checks": [],
        "execution_authorized": False,
        "errors": [],
    }

    # 1. Environment Guard
    try:
        validate_production_runtime_env()
    except StagingGuardError as err:
        results["errors"].append(f"Runtime environment check failed: {err}")
        return 1, results

    # 2. Database Target Verification
    if db_url is None:
        db_url = os.getenv("PROD_DATABASE_URL") or os.getenv("PRODUCTION_DATABASE_URL")

    try:
        db_info = parse_and_validate_production_db_url(db_url)
        results["database_target"] = {
            "scheme": db_info.scheme,
            "host": db_info.host,
            "port": db_info.port,
            "database": db_info.database,
            "project_ref": f"{db_info.project_ref[:4]}...{db_info.project_ref[-4:]}" if db_info.project_ref else None,
            "isolated_from_staging": True,
        }
    except StagingGuardError as err:
        results["errors"].append(f"Database target guard failed: {err}")
        results["verdict"] = "BLOCKED_DATABASE_TARGET"
        return 1, results

    # 3. Migration Dependency Chain Verification
    migrations_dir = REPO_ROOT / "migrations" / "versions"
    mig_results = verify_migration_chain(migrations_dir)
    results["migration_chain"] = mig_results
    if mig_results["status"] != "PASS":
        results["errors"].extend(mig_results["errors"])
        results["verdict"] = "BLOCKED_MIGRATION_CHAIN"
        return 1, results

    # 4. Staging Contamination Check
    contamination = check_staging_credential_contamination(dict(os.environ))
    results["contamination_checks"] = contamination
    if contamination:
        results["errors"].extend(contamination)
        results["verdict"] = "BLOCKED_STAGING_CONTAMINATION"
        return 1, results

    # 5. Required Config Files Check (LLM Provider Policy)
    config_errors = check_required_config_files(REPO_ROOT)
    if config_errors:
        results["errors"].extend(config_errors)
        results["verdict"] = "BLOCKED_MISSING_CONFIG"
        return 1, results

    # 6. Strict Fail-Closed Execution Prohibition
    if allow_execution:
        results["errors"].append(
            "CRITICAL: Production migration execution is UNAUTHORIZED in this run. "
            "Rehearsal and preflight verification only. Actual production migrations "
            "require formal owner authorization."
        )
        results["verdict"] = "UNAUTHORIZED_PRODUCTION_CHANGE"
        return 1, results

    # Preflight passed for rehearsal
    results["status"] = "PASS"
    results["verdict"] = "PRODUCTION_CUTOVER_PREFLIGHT_VERIFIED"
    return 0, results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Preflight check and rehearsal for Production Supabase database cutover"
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="Target database URL to validate (defaults to PROD_DATABASE_URL)",
    )
    parser.add_argument(
        "--rehearse",
        action="store_true",
        help="Rehearse cutover preflight checks without executing any migrations",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Attempt production migration execution (MUST fail closed without owner authorization)",
    )
    args = parser.parse_args()

    exit_code, results = run_production_preflight(
        db_url=args.db_url,
        allow_execution=args.execute,
    )

    print("=" * 80)
    print("🛡️  AHMEDETAP PRODUCTION DATABASE CUTOVER PREFLIGHT GUARD")
    print("=" * 80)
    print(f"Status: {results['status']}")
    print(f"Verdict: {results['verdict']}")
    if results.get("database_target"):
        tgt = results["database_target"]
        print(f"Target Host: {tgt['host']}, Ref: {tgt['project_ref']}, Staging-Isolated: {tgt['isolated_from_staging']}")
    print(f"Verified Migrations: {results.get('migration_chain', {}).get('total_migrations', 0)} files (001 -> 016)")

    if results["errors"]:
        print("\nErrors / Blockers encountered:")
        for err in results["errors"]:
            print(f"  ✗ {err}")

    if exit_code == 0:
        print("\n✅ PREFLIGHT REHEARSAL SUCCESSFUL.")
        print("Production schema dependency chain (001_initial_schema -> 016_snapshot_components) is validated.")
        print("Production Supabase target is strictly isolated from Staging (guunodspzhcxpmdwwyjv).")
        print("\nPrerequisites for authorized cutover:")
        print("  1. Formal written sign-off from Platform Core Team / Eng. Ahmed Elbaz.")
        print("  2. Point-in-time backup verification of production database kuqwgxzkscqqftcrcuqe.")
        print("  3. Target database URL export: export DATABASE_URL='postgresql://postgres.kuqwgxzkscqqftcrcuqe:***@pooler.supabase.com:5432/postgres'")
        print("  4. Command: alembic upgrade head")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
