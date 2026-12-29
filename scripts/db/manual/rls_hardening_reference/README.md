# RLS hardening — operator reference (NOT part of the automatic migration chain)

`030_force_rls_tenant_tables.py` and `031_quarantine_default_tenant_rows.py` are kept
here as **reference implementations only**. Nothing in this directory is applied by
`alembic upgrade head`, by the HF Space startup gate, or by any workflow.

## Why they were removed from `migrations/versions/` (incident 2026-12-29)

The production HF Space entered `RUNTIME_ERROR` right after the merge that shipped
them. The container log showed:

    RuntimeError: Database init failed in production/staging environment:
    RLS FORCE migration aborted: tenant-scoped tables missing from the database
    (008 must run first): ['sessions', 'audit_log', 'security_events', 'study_jobs', 'mfa_credentials']

Root cause: the production database schema was **not** created by the migration chain
from scratch — its `alembic_version` claims migrations 001–029 are applied, yet five
tables that migrations 001/003/005 define (and that have no SQLAlchemy models, so
`create_all` never creates them) do not exist there. Migration 030 treated their
absence as a hard error and the startup gate fails closed in production.

The alembic transaction rolled back, so **no RLS/quarantine change was applied to
production data**.

## Hazards that an operator procedure MUST resolve before applying anything

1. **Schema drift** — the live schema differs from the chain. Any procedure must
   enumerate `information_schema.tables` first and act only on tables that exist.
2. **Platform-wide rows** — `roles`, `permissions` and `user_roles` carry the default
   `tenant_id` but are shared by every tenant. A per-tenant policy (or the 031
   quarantine move) would make them invisible to ordinary tenants and break RBAC.
   They need an explicit platform-wide policy design first.
3. **Connection role** — `FORCE ROW LEVEL SECURITY` binds the table owner. Whether the
   application role is owner / `BYPASSRLS` on the managed database decides if the
   policies become effective or stay inert. This must be verified with the DBA.
4. **Backup** — take a snapshot before any DDL/DML (`DEPLOYMENT_ROLLBACK.md` §4).

Applying this hardening is an owner decision (it modifies the production database).
