# ADR-0006: Adopt Alembic Migration 023 for Durable Dual-Control Audit Events

## Status

**Implemented** - Adopted on 2026-11-18 (Commit `e858c182509efa4d915075f039d75f8d86aa56c7`)

## Context

Prior to this decision, Dual-Control approval requests and transitions were tracked in an in-memory structure (`_ApprovalsStore`) that lacked persistent, append-only cryptographic audit logging across application restarts. In addition, concurrent approvals risked race conditions without row-level locking on the underlying database rows. Furthermore, in REV6 audit analysis, an inadvertent cache clearing routine threatened to wipe database state rather than merely clearing local cache entries.

To satisfy high-assurance Maker-Checker compliance and regulatory audit invariants:
1. Approval transitions must be durable and append-only in PostgreSQL.
2. Concurrent approval or rejection attempts must be serialized via row-level locking (`SELECT ... FOR UPDATE`).
3. Audit events must be cryptographically chained using SHA-256 (`previous_hash` and `event_hash`).
4. Any failure to persist the audit event within the active transaction must fail closed (`raise`), rolling back the entire state transition.
5. In-memory cache clearing must be non-destructive (`super().clear()` without executing `delete(PendingAction)` on the database).

## Decisions Applied (D-1)

1. **Alembic Migration 023:**
   - Migration file: `migrations/versions/023_add_dual_control_audit_events_table.py`
   - Revision ID: `023_add_dual_control_audit_events_table`
   - Down Revision: `022_add_uq_pilot_entitlements_approval_ref`
   - Full transactional upgrade and downgrade implementations.

2. **Database Model `DualControlAuditEvent`:**
   - Declared in `api/approvals.py` (`DualControlAuditEvent`, table `dual_control_audit_events`) with 10 explicit columns:
     - `event_id` (String(64), Primary Key)
     - `request_id` (String(64), Indexed, Foreign Reference)
     - `tenant_id` (String(64), Indexed, Nullable)
     - `event_type` (String(32), Indexed, e.g. `REQUEST_CREATED`, `REQUEST_APPROVED`, `REQUEST_REJECTED`)
     - `actor_user_id` (String(64), Nullable)
     - `actor_role` (String(32), Nullable)
     - `timestamp` (DateTime(timezone=True), Default UTC)
     - `previous_hash` (String(64), Nullable)
     - `event_hash` (String(64), Cryptographic Hash)
     - `details` (JSON / JSONB, Execution Metadata)

3. **Row-Level Locking & Atomic Transitions:**
   - Implemented in `api/dual_control.py` at line 317 (approval path) and line 440 (rejection/transition path) using `select(PendingAction).where(PendingAction.id == request_id).with_for_update()`.
   - Guaranteed atomic state transition in PostgreSQL, eliminating double-approval race conditions.

4. **Cryptographic SHA-256 Hash Chaining:**
   - Each audit record calculates `event_hash = sha256(event_id|request_id|tenant_id|event_type|actor_user_id|previous_hash|details)`.
   - The insertion is executed in `_db_record_audit_event_in_session()`, strictly within the same database transaction.
   - Fail-closed invariant: If audit logging fails, the transaction is aborted and rolled back (`except Exception: logger.error(...) -> raise`).

5. **Non-Destructive In-Memory Store:**
   - `_ApprovalsStore.clear()` explicitly invokes `super().clear()` only, with docstring confirming it does NOT mutate or delete records from PostgreSQL.

6. **Test Alignment & Startup Gates:**
   - `tests/test_fix27_alembic_startup_gate.py` and `tests/test_dr_resilience_drill.py` updated to assert `head_rev == "023_add_dual_control_audit_events_table"`.
   - `scripts/verify_pg_schema.py` updated to verify migration 023 application and `dual_control_audit_events` schema completeness.

## Empirical Verification Evidence

- Live Staging `/readyz` at `https://bazahmedux-ahmedetap.hf.space/readyz` returns:
  `"schema_version": "023_add_dual_control_audit_events_table"`,
  `"db_migration_revision": "023_add_dual_control_audit_events_table"`,
  `"project_ref": "guunodspzhcxpmdwwyjv"`.
- Automated test suite `tests/test_dual_control_remediation_p0.py` PASSED (100%).
- Schema verification script `python scripts/verify_pg_schema.py` PASSED (100%).
