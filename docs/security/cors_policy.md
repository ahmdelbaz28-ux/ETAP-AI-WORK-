# AhmedETAP CORS Security Policy (F-PA-1)

## 1. Policy Summary
AhmedETAP enforces a **fail-closed, explicit-origin allowlist** via `api/cors.py` (`CORSMiddleware`) across both `hf-space/app.py` and `api/routes.py`, and via `cloudflare/worker.staging.js` on the staging edge proxy.

- **No arbitrary origin reflection**: Requests from unlisted origins never receive `Access-Control-Allow-Origin`.
- **Credentials restricted to allowlisted origins**: `Access-Control-Allow-Credentials: true` is emitted **only** when `Origin` exactly matches the environment-isolated allowlist.
- **Unlisted origins**:
  - `OPTIONS` preflight requests receive `HTTP 403` (`Disallowed CORS origin`) with `Vary: Origin` and zero `Access-Control-Allow-*` headers.
  - Regular requests (`GET`/`POST`/etc.) receive zero `Access-Control-Allow-*` and zero `Access-Control-Expose-Headers` headers, with `Vary: Origin`.
- **Missing `Origin` header**: No `Access-Control-Allow-*` headers are emitted.
- **Wildcards and regexes forbidden**: `*` and `allow_origin_regex` are rejected at configuration and middleware construction time.

## 2. Environment-Isolated Allowlists (`api/environment.py`)

| Environment | Explicit Default Origins |
|---|---|
| `production` (`prod`, `prd`) | `https://etap-ai-work.vercel.app`, `https://ahmdelbaz28-ahmedetap-platform.hf.space`, `https://huggingface.co` |
| `staging` (`stage`, `stg`) | `https://etap-ai-work-staging.vercel.app`, `https://bazahmedux-ahmedetap.hf.space`, `https://ahmedetap-staging-proxy.ahmedetap.workers.dev`, `https://huggingface.co` |
| `development` / `test` | `http://localhost:3000`, `http://localhost:5173`, `http://127.0.0.1:3000`, `http://127.0.0.1:5173`, `https://etap-ai-work-staging.vercel.app`, `https://bazahmedux-ahmedetap.hf.space`, `https://huggingface.co` |

Additional explicit `http`/`https` origins may be supplied via `EXTRA_CORS_ORIGINS`, `ENGINEERING_SERVICE_CORS_ORIGINS`, or `CORS_ALLOWED_ORIGINS`. Wildcards (`*`) are ignored and `localhost`/`127.0.0.1` entries are rejected in `staging` and `production`.

## 3. Verification
Automated tests live in `tests/test_cors_strict_allowlist.py` and `tests/test_engineering_service.py` (`TestCORS`).
