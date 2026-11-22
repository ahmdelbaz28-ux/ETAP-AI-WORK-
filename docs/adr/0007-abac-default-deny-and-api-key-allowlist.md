# ADR-0007: ABAC Default-Deny Authorization and Engineering API Key Positive Allowlist

## Status

**Implemented** - Adopted on 2026-11-18 (Commit `e858c182509efa4d915075f039d75f8d86aa56c7`), refined on 2026-11-19 (Commit `c8fe47ca81e5272c6efdd0b998285297cfe7c51a`)

## Context

Previous iterations of the platform's Attribute-Based Access Control (ABAC) middleware defaulted unknown routes to a generic `"read"` action. This posed a security risk where unmapped or newly added endpoints could inadvertently permit unauthenticated or unauthorized access. In addition, service API keys (`X-API-Key`) could theoretically be passed to sensitive administrative or Maker-Checker dual-control endpoints.

To enforce zero-trust fail-closed security:
1. All routes not explicitly mapped under a formal permission rule must default-deny.
2. Engineering API keys (`X-API-Key`) must be strictly constrained to an explicit positive allowlist of computational endpoints.
3. Sensitive human-governed routes (Dual-Control, Settings, Kill-Switch, Approvals, User Management) must reject API keys even if valid.
4. Public paths (`/version`, `/healthz`, `/readyz`, public auth endpoints) must be verified before default-deny to avoid breaking operational probes.

## Decisions Applied (D-2)

1. **Default-Deny Action Resolution:**
   - Implemented in `security/abac.py` within `resolve_action(method, path)`.
   - Any HTTP request targeting an unmapped path returns `"unmapped"`.
   - The ASGI middleware catches `"unmapped"` and returns HTTP 403 `UNMAPPED_ROUTE_ACCESS_DENIED`.

2. **Positive Allowlist for Engineering API Keys:**
   - Declared as `ENGINEERING_API_KEY_ALLOWLIST` (12 explicit prefixes):
     - `/api/v1/studies`
     - `/api/v1/knowledge`
     - `/api/v1/scada/live`
     - `/api/v1/digital-twin/status`
     - `/api/v1/benchmark`
     - `/api/v1/ml/capabilities`
     - `/api/v1/context/retrieve`
     - `/api/v1/context/impact`
     - `/api/v1/agents`
     - `/api/v1/export`
     - `/api/v1/exports`
     - `/api/v1/reports`
   - Verified via `is_api_key_allowed(path)`.

3. **Human-Only Protection (`_HUMAN_ONLY_PREFIXES`):**
   - Routes under `_HUMAN_ONLY_PREFIXES` permanently reject API keys with HTTP 403 `API_KEY_ACCESS_RESTRICTED`, requiring authentic user JWT sessions:
     - `/api/v1/dual-control`
     - `/api/v1/settings`
     - `/api/v1/agents/etap-gui/safety`
     - `/api/v1/agents/etap-gui/kill-switch`
     - `/api/v1/agents/etap-gui/siem`
     - `/api/v1/agents/etap-gui`
     - `/api/v1/approvals`
     - `/api/v1/users`
     - `/api/v1/roles`
     - `/api/v1/permissions`
     - `/api/v1/audit`

4. **Comprehensive 13-Category Route Inventory in `resolve_action`:**
   - Category 1 (Studies): `/api/v1/studies/run`, `/types`, `/status`, `/studies`
   - Category 2 (Dual-Control): `/api/v1/dual-control/request`, `/approve`, `/reject`, `/pending`, `/qr`
   - Category 3 (Settings & Keys): `/api/v1/settings/keys`, `/health`, `/settings`
   - Category 4 (Safety & Kill-Switch): `/safety/kill-switch`, `/deactivate`, `/safety`, `/siem`
   - Category 5 (Agents): `/api/v1/agents/etap-expert/chat`, `/etap-gui/chat`, `/agents`
   - Category 6 (Telemetry, SCADA, Digital Twin, ML): `/api/v1/scada`, `/digital-twin`, `/benchmark`, `/knowledge`, `/context`, `/ml`, `/predict`
   - Category 7 (Approvals): `/api/v1/approvals`
   - Category 8 (Reports & Exports): `/api/v1/export`, `/api/v1/exports`, `/api/v1/reports`
   - Category 9 (Projects & Assets): `/api/v1/projects`, `/api/v1/assets`
   - Category 10 (Templates & Data Import): `/api/v1/templates`, `/api/v1/data-import`, `/api/v1/data/import`
   - Category 11 (Feature Flags & Results): `/api/v1/feature-flags`, `/api/v1/results`
   - Category 12 (Chat & Streaming): `/api/v1/chat`, `/api/v1/ws-ticket`
   - Category 13 (Notifications & Email): `/api/v1/notifications`, `/api/v1/email`

5. **Operational Ordering:**
   - Public route inspection (`_is_bounded_public_path`) executes prior to default-deny enforcement, ensuring `/healthz`, `/version`, `/readyz`, and CSRF routes remain accessible.

## Empirical Verification Evidence

- 45 automated ABAC tests pass with 100% success (`tests/test_abac.py`, `tests/test_abac_remediation_p0.py`, `tests/test_abac_cors_integration.py`).
- 28-capability verification on live Staging (`bazahmedux-ahmedetap.hf.space` and Cloudflare Worker proxy) results in:
  - 14 PASS (HTTP 200)
  - 7 EXPECTED_POLICY_BLOCK (HTTP 403)
  - 5 NOT_EXPOSED_ON_THIS_ENDPOINT (Internal Service Engines)
  - **0 FAIL** (Zero cloud authorization failures).
