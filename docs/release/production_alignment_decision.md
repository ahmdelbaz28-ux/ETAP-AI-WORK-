# Architecture Decision Record: Production API Documentation Alignment

**Date:** 2026-11-17  
**Status:** APPROVED / IMPLEMENTED  
**Owner:** Senior Security Engineer / Platform Core Team  
**Scope:** `api/routes.py`, `hf-space/app.py`, `tests/test_production_docs_disabled.py`

---

## 1. Context & Security Threat Modeling

A forensic audit of public-facing endpoints revealed that Swagger UI (`/docs`) and OpenAPI JSON (`/openapi.json`) were accessible on the historical production deployment (`ahmdelbaz28-ahmedetap-platform.hf.space` running commit `1444a6e577d20093a1cbdb3fe75a0d586c162e2b`).

Allowing unauthenticated, unrestricted access to API documentation and schemas in production presents several risks:
- **API Schema Enumeration:** Attackers can crawl all operational, internal, and administrative endpoints.
- **Payload & Data Model Disclosure:** Pydantic schemas reveal validation bounds, model attributes, and internal object structures.
- **Attack Surface Amplification:** Automated vulnerability scanners leverage OpenAPI schemas to craft targeted exploit payloads.

---

## 2. Decision & Remediation

1. **Unconditional Disablement in Production & Staging:**
   In `api/routes.py` and `hf-space/app.py`, FastAPI is instantiated with:
   ```python
   _is_prod = is_production_environment()
   _enable_docs = (not _is_prod) and (os.environ.get("ENABLE_DOCS", "true").lower() in ("true", "1"))
   
   app = FastAPI(
       ...
       docs_url="/docs" if _enable_docs else None,
       redoc_url="/redoc" if _enable_docs else None,
       openapi_url="/openapi.json" if _enable_docs else None,
   )
   ```
2. **Fail-Closed Environment Resolution:**
   `is_production_environment()` evaluates canonical environment variables (`ENVIRONMENT`, `ENV`, `APP_ENV`). If any variable resolves to `production`, `staging`, or encounters contradictory configurations, it fails closed, strictly returning `True` (production mode).
3. **Automated Verification:**
   Regression test `tests/test_production_docs_disabled.py` verifies that:
   - When running under `ENVIRONMENT=production`, requests to `/docs`, `/redoc`, and `/openapi.json` return `HTTP 404 Not Found`.
   - In local development mode (`ENVIRONMENT=development`), documentation is accessible if `ENABLE_DOCS=true`.

---

## 3. Production Deployment Alignment

- **Current Production Build:** `1444a6e577d20093a1cbdb3fe75a0d586c162e2b` (legacy, pre-remediation).
- **Remediation Status on Candidate:** Implemented on `infra/staging-environment-bootstrap` (PR #722).
- **Production Rollout Gate:** This hardening will take effect in Production automatically upon owner authorization and deployment of the approved candidate release. Direct mutation of the production environment is strictly prohibited prior to merge.
