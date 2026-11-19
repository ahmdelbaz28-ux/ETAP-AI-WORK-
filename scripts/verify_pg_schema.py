#!/usr/bin/env python3
"""
scripts/verify_pg_schema.py
---------------------------
Verifies PostgreSQL database schema state and migration completeness:
1. Checks alembic_version.version_num column width (must be VARCHAR(64) or wider)
2. Checks latest alembic migration status (specifically 022 and 023)
3. Specifically verifies unique constraint (contype = 'u') on column approval_ref of pilot_entitlements
4. Checks dual_control_audit_events table existence and column completeness
5. Emits evidence JSON without leaking any credentials or secrets.

Usage:
    python scripts/verify_pg_schema.py [--out docs/evidence/verify_pg_schema_result.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlparse

import psycopg2
from psycopg2.extras import RealDictCursor


def _get_connection():
    # Resolve connection string safely
    db_url = (
        os.environ.get("TEST_PG_URL")
        or os.environ.get("TEST_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
    )
    if not db_url:
        # Default local verification endpoint (WSL/Docker test environment)
        host = os.environ.get("PGHOST", "127.0.0.1")
        port = int(os.environ.get("PGPORT", "54329"))
        user = os.environ.get("PGUSER", "postgres")
        password = os.environ.get("PGPASSWORD", "postgres")
        dbname = os.environ.get("PGDATABASE", "etap_test")
        return psycopg2.connect(
            host=host, port=port, user=user, password=password, dbname=dbname
        )

    parsed = urlparse(db_url)
    clean_scheme = parsed.scheme.split("+")[0]
    if clean_scheme not in ("postgresql", "postgres"):
        raise ValueError(f"verify_pg_schema requires PostgreSQL, got {parsed.scheme}")

    return psycopg2.connect(db_url)


def verify_schema(conn=None) -> Dict[str, Any]:
    close_conn = False
    if conn is None:
        conn = _get_connection()
        close_conn = True
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. Inspect alembic_version table schema
            cur.execute(
                """
                SELECT column_name, data_type, character_maximum_length
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'alembic_version'
                """
            )
            cols = {row["column_name"]: row for row in cur.fetchall()}
            if "version_num" not in cols:
                raise RuntimeError("alembic_version table or version_num column not found")

            v_col = cols["version_num"]
            v_type = v_col["data_type"]
            v_len = v_col["character_maximum_length"]

            # 2. Inspect applied alembic versions
            cur.execute("SELECT version_num FROM alembic_version")
            versions = [r["version_num"] for r in cur.fetchall()]

            # 3. Specifically verify unique constraint (contype = 'u') on column approval_ref of table pilot_entitlements
            cur.execute(
                """
                SELECT c.conname, c.contype, a.attname
                FROM pg_constraint c
                JOIN pg_class t ON c.conrelid = t.oid
                JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
                WHERE t.relname = 'pilot_entitlements'
                  AND c.contype = 'u'
                  AND a.attname = 'approval_ref'
                """
            )
            unique_rows = cur.fetchall()
            has_unique_approval_ref = len(unique_rows) > 0

            # Also inspect all constraints on pilot_entitlements
            cur.execute(
                """
                SELECT conname, contype
                FROM pg_constraint
                WHERE conrelid = 'pilot_entitlements'::regclass
                """
            )
            constraints = {r["conname"]: r["contype"] for r in cur.fetchall()}

            # 4. Inspect table dual_control_audit_events and its schema
            cur.execute(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'dual_control_audit_events'
                ORDER BY ordinal_position
                """
            )
            audit_cols = cur.fetchall()
            dual_control_audit_events_table_exists = len(audit_cols) > 0
            dual_control_audit_events_cols = [r["column_name"] for r in audit_cols]
            expected_audit_cols = {
                "event_id",
                "request_id",
                "tenant_id",
                "event_type",
                "actor_user_id",
                "actor_role",
                "timestamp",
                "previous_hash",
                "event_hash",
                "details",
            }
            dual_control_audit_events_schema_complete = expected_audit_cols.issubset(
                set(dual_control_audit_events_cols)
            )

            # 5. Check migration applications
            migration_023_applied = any(
                "023_add_dual_control_audit_events_table" in v for v in versions
            )
            migration_022_applied = any(
                "022_add_uq_pilot_entitlements_approval_ref" in v for v in versions
            ) or (migration_023_applied and has_unique_approval_ref)

            is_width_adequate = (v_len is not None and v_len >= 64) or (
                v_type in ("text", "character varying") and (v_len is None or v_len >= 64)
            )

            all_passed = (
                is_width_adequate
                and migration_022_applied
                and migration_023_applied
                and has_unique_approval_ref
                and dual_control_audit_events_table_exists
                and dual_control_audit_events_schema_complete
            )

            return {
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "status": "PASS" if all_passed else "FAIL",
                "alembic_version_column": {
                    "column_name": "version_num",
                    "data_type": v_type,
                    "character_maximum_length": v_len,
                    "capacity_sufficient_for_64char_revisions": is_width_adequate,
                },
                "alembic_versions": versions,
                "migration_022_applied": migration_022_applied,
                "migration_023_applied": migration_023_applied,
                "pilot_entitlements_constraints": list(constraints.keys()),
                "pilot_entitlements_unique_approval_ref": has_unique_approval_ref,
                "unique_approval_ref_constraint_present": has_unique_approval_ref,
                "dual_control_audit_events_table_exists": dual_control_audit_events_table_exists,
                "dual_control_audit_events_columns": dual_control_audit_events_cols,
                "dual_control_audit_events_schema_complete": dual_control_audit_events_schema_complete,
            }
    finally:
        if close_conn:
            conn.close()


def main():
    parser = argparse.ArgumentParser(description="Verify PostgreSQL schema and migration status")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("docs/evidence/verify_pg_schema_result.json"),
        help="Path to output JSON evidence",
    )
    args = parser.parse_args()

    results = verify_schema()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(json.dumps(results, indent=2))
    if results["status"] != "PASS":
        sys.exit(1)


if __name__ == "__main__":
    main()
