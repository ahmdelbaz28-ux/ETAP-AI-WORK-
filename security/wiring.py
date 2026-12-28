"""
Security Middleware Wiring
==========================
يسجِّل RASP + ABAC middleware على FastAPI app.

الـ RASP و ABAC موجودان في security/rasp.py + security/abac.py (1,110 LOC)
لكن **غير مسجَّلين** على الـ FastAPI app — أي أنهم dead code.

هذا الـ module يوفر:
  - install_security_middleware(app): يسجِّل كل middleware الأمني
  - verify_security_wiring(app): يتحقق من التسجيل
  - RASPMiddleware: wrapper حول RASPEngine يعمل كـ Starlette middleware

Branch: fix/security-wiring-rasp-abac
Refs: PRODUCTION_PLAN/01_SELF_CRITICISM.md §3.6 #23-24
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

# ─── Request body cap (shared with api/routes.py _BodySizeLimitMiddleware) ──
# SECURITY (X-0cbd88285f / F-78458525f0): RASPMiddleware used to buffer the
# ENTIRE request body before any size check — an unauthenticated client could
# stream gigabytes of body into worker memory. The cumulative buffered byte
# count is now capped; reading stops at the cap and the request is rejected
# with 413 before the body is ever joined or inspected. The same env knob and
# default as api/routes.py (ENGINEERING_SERVICE_MAX_BODY_SIZE, 50 MiB) so both
# layers enforce one consistent limit.
_MAX_BODY_BYTES: int = int(os.environ.get("ENGINEERING_SERVICE_MAX_BODY_SIZE", "52_428_800"))


class _BodyTooLargeError(Exception):
    """Raised when the buffered request body exceeds _MAX_BODY_BYTES."""


# ─── RASP Middleware (wrapper around RASPEngine) ──────────────────


try:
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response

    _HAS_STARLETTE = True
except ImportError:
    _HAS_STARLETTE = False
    Request = None  # type: ignore[assignment,misc]
    JSONResponse = None  # type: ignore[assignment,misc]
    Response = None  # type: ignore[assignment,misc]


if _HAS_STARLETTE:

    class RASPMiddleware:
        """FastAPI/Starlette middleware for RASP attack detection.

        Wraps the RASPEngine from security/rasp.py. Inspects incoming
        request data (query params, body, path, headers) against attack
        detection rules. Blocks requests that match BLOCK-action rules.

        Implemented as pure ASGI middleware (not ``BaseHTTPMiddleware``)
        so StreamingResponse/SSE bodies (chat P4b) are never routed
        through BaseHTTPMiddleware's anyio memory stream.

        Parameters
        ----------
        app : ASGI app
            The FastAPI/Starlette application.
        engine : RASPEngine, optional
            Pre-configured RASP engine. If not provided, creates one
            with default rules via create_default_rasp_engine().
        public_paths : list[str], optional
            Path prefixes that bypass RASP checks (default: health/docs).
        """

        def __init__(
            self,
            app: Any,
            engine: Any | None = None,
            public_paths: list[str] | None = None,
            body_exempt_paths: list[str] | set[str] | None = None,
        ) -> None:
            self.app = app
            if engine is None:
                try:
                    from security.rasp import create_default_rasp_engine

                    engine = create_default_rasp_engine()
                except ImportError as exc:
                    logger.error("Failed to import RASPEngine: %s", exc)
                    engine = None
            self.engine = engine
            # Gate K.2: Voice transcript sanitization endpoint accepts arbitrary user speech
            # (e.g. "select bus 1 from feeder 2") behind JWT RBAC + rate-limit + regex sanitizer
            # and executes no DB/shell/FS calls, so inspect path/query/headers only.
            self._body_exempt_paths: set[str] = (
                set(body_exempt_paths)
                if body_exempt_paths is not None
                else {"/api/v1/audio/sanitize", "/api/v1/audio/transcribe"}
            )
            if public_paths:
                self._public_paths = list(public_paths)
            else:
                from api.environment import is_production_environment

                base_paths = [
                    "/health",
                    "/health/deep",
                    "/ready",
                    "/readyz",
                    "/version",
                    "/docs",
                    "/redoc",
                    "/openapi.json",
                    "/api/v1/docs",
                    "/api/v1/redoc",
                    "/api/v1/openapi.json",
                ]
                if not is_production_environment():
                    base_paths.extend([
                        "/metrics",
                        "/prometheus",
                    ])
                self._public_paths = base_paths

        def _extract_multipart_boundary(self, content_type: str) -> bytes | None:
            """Extract boundary bytes from multipart Content-Type header."""
            for part in content_type.split(";"):
                part = part.strip()
                if part.startswith("boundary="):
                    return part.split("=", 1)[1].strip("\"'").encode()
            return None

        def _parse_multipart_form_fields(
            self, body_bytes: bytes, content_type: str
        ) -> dict[str, str]:
            """Extract non-file text form fields from a multipart body."""
            form_fields: dict[str, str] = {}
            boundary = self._extract_multipart_boundary(content_type)
            if not boundary:
                return form_fields

            import re

            try:
                for section in body_bytes.split(b"--" + boundary):
                    if b"\r\n\r\n" not in section:
                        continue
                    headers_part, val_part = section.split(b"\r\n\r\n", 1)
                    headers_text = headers_part.decode("utf-8", errors="ignore")
                    if "filename=" in headers_text.lower():
                        continue
                    m = re.search(r'name="([^"]+)"', headers_text)
                    if m:
                        form_fields[m.group(1)] = val_part.rstrip(b"\r\n").decode(
                            "utf-8", errors="replace"
                        )
            except Exception:
                pass
            return form_fields

        def _safe_parse_json_body(self, body_bytes: bytes) -> Any:
            """Parse JSON body or fall back to raw string."""
            try:
                return json.loads(body_bytes)
            except (json.JSONDecodeError, UnicodeDecodeError):
                return body_bytes.decode("utf-8", errors="replace")

        async def _extract_body_and_replay(
            self, receive: Any, inspect_data: dict[str, Any], content_type: str = ""
        ) -> Any:
            try:
                body_chunks: list[bytes] = []
                total_bytes = 0
                overflow = False
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        # Upstream stopped the read (e.g. the outer body-size
                        # middleware cut the stream at the cap) — no further
                        # body will arrive; treat as end-of-body.
                        break
                    if message["type"] != "http.request":
                        continue
                    chunk = message.get("body") or b""
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_BODY_BYTES:
                        # SECURITY (X-0cbd88285f): stop reading at the cap —
                        # never append an unbounded number of chunks.
                        overflow = True
                        break
                    body_chunks.append(chunk)
                    if not message.get("more_body", False):
                        break
                if overflow:
                    raise _BodyTooLargeError()
                body_bytes = b"".join(body_chunks)

                _replayed = False

                async def receive_replay() -> dict[str, Any]:
                    nonlocal _replayed
                    if not _replayed:
                        _replayed = True
                        return {
                            "type": "http.request",
                            "body": body_bytes,
                            "more_body": False,
                        }
                    import asyncio

                    await asyncio.sleep(86400)

                if body_bytes:
                    if content_type.startswith("multipart/"):
                        inspect_data["body"] = self._parse_multipart_form_fields(
                            body_bytes, content_type
                        )
                    else:
                        inspect_data["body"] = self._safe_parse_json_body(body_bytes)
                return receive_replay
            except _BodyTooLargeError:
                # SECURITY: the cap must reject the request, never degrade to
                # an unbuffered pass-through (which would swallow the limit).
                raise
            except Exception:
                return receive

        async def _check_and_block_rasp(
            self, results: list, path: str, method: str, scope: Any, receive: Any, send: Any
        ) -> bool:
            for result in results:
                if result.action.value == "block":
                    logger.warning(
                        "RASP BLOCKED request: rule=%s severity=%s field=%s path=%s method=%s",
                        result.rule_name,
                        result.severity.value,
                        result.matched_field,
                        path,
                        method,
                    )
                    response = JSONResponse(
                        status_code=403,
                        content={
                            "error": "Request blocked by security policy",
                            "rule": result.rule_name,
                            "severity": result.severity.value,
                            "trace_id": scope.get("state", {}).get("trace_id", ""),
                        },
                    )
                    await response(scope, receive, send)
                    return True
            for result in results:
                if result.action.value == "log":
                    logger.info(
                        "RASP LOGGED: rule=%s field=%s path=%s",
                        result.rule_name,
                        result.matched_field,
                        path,
                    )
            return False

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            """Inspect request + block if attack detected."""
            if scope["type"] != "http" or self.engine is None or not self.engine.enabled:
                await self.app(scope, receive, send)
                return

            request = Request(scope)
            path = scope.get("path") or request.url.path
            if any(path.startswith(p) for p in self._public_paths):
                await self.app(scope, receive, send)
                return

            safe_headers = _filter_safe_headers(request.headers)
            inspect_data: dict[str, Any] = {
                "path": path,
                "query": dict(request.query_params),
                "headers": safe_headers,
            }

            downstream_receive = receive
            if request.method in ("POST", "PUT", "PATCH") and path not in self._body_exempt_paths:
                content_type = request.headers.get("content-type", "").lower()
                try:
                    downstream_receive = await self._extract_body_and_replay(
                        receive, inspect_data, content_type
                    )
                except _BodyTooLargeError:
                    logger.warning(
                        "RASP rejected oversized request body (%d byte cap): %s %s",
                        _MAX_BODY_BYTES,
                        request.method,
                        path,
                    )
                    response = JSONResponse(
                        status_code=413,
                        content={"detail": "Request body too large"},
                    )
                    await response(scope, receive, send)
                    return

            results = self.engine.inspect(inspect_data)
            blocked = await self._check_and_block_rasp(
                results, path, request.method, scope, receive, send
            )
            if blocked:
                return

            await self.app(scope, downstream_receive, send)


EXCLUDED_RASP_HEADERS = frozenset({
    "origin",
    "referer",
    "host",
    "cookie",
    "authorization",
    "user-agent",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "sec-fetch-site",
    "sec-fetch-mode",
    "sec-fetch-dest",
})


def _filter_safe_headers(headers: Any) -> dict[str, str]:
    """Filter out standard browser navigation / identity headers from RASP inspection."""
    return {
        k: v for k, v in headers.items() if k.lower() not in EXCLUDED_RASP_HEADERS
    }


def _is_hardened_environment() -> bool:
    try:
        from api.environment import _PROD_ENVIRONMENTS, get_environment

        return get_environment() in _PROD_ENVIRONMENTS
    except Exception:
        env = (os.environ.get("ENVIRONMENT") or os.environ.get("ENV") or "").strip().lower()
        return env in ("production", "staging", "prod", "stage", "stg", "prd")


def _register_rasp_middleware(app: Any, enabled: bool) -> None:
    if not enabled:
        return
    if not _HAS_STARLETTE:
        if _is_hardened_environment():
            raise RuntimeError("Starlette is required to register RASPMiddleware in production/staging")
        return
    try:
        app.add_middleware(RASPMiddleware)
        logger.info("✅ RASPMiddleware registered")
    except Exception as exc:
        logger.error("❌ Failed to register RASPMiddleware: %s", exc)
        if _is_hardened_environment():
            raise RuntimeError(
                f"RASP middleware registration failed in production/staging: {exc}"
            ) from exc


def _register_abac_middleware(app: Any, enabled: bool) -> None:
    if not enabled:
        return
    if not _HAS_STARLETTE:
        if _is_hardened_environment():
            raise RuntimeError("Starlette is required to register ABACMiddleware in production/staging")
        return
    try:
        from api.shared_handlers import AUTH_PUBLIC_PATHS, PUBLIC_PATHS
        from security.abac import ABACMiddleware  # type: ignore

        all_public = sorted(
            PUBLIC_PATHS
            | AUTH_PUBLIC_PATHS
            | {
                "/",
                "/health",
                "/healthz",
                "/ready",
                "/readyz",
                "/version",
                "/api/health",
                "/api/v1/version",
                "/api/v1/info",
                "/api/v1/csrf",
                "/api/v1/csrf/token",
                "/api/v1/auth",
                "/api/v1/email/webhooks",
                "/api/v1/webhooks",
                "/assets",
                "/static",
                "/favicon",
                # Launch-audit R16 (cosmetic): the Vite build ships additional
                # static assets at the UI ROOT (next to index.html). The bounded
                # prefix matcher in ABACMiddleware only treats "/favicon" as the
                # exact path or a "/favicon/..." subtree, so the real files
                # (/favicon.ico, /favicon.svg, /apple-touch-icon.png, ...) fell
                # through to the JWT branch and returned 401. These are exact
                # FILE paths (never prefixes) for public static assets — safe
                # to expose and required for any browser to render the app.
                "/favicon.ico",
                "/favicon.svg",
                "/apple-touch-icon.png",
                "/ahmed_etap_logo.png",
                "/icons.svg",
                "/logo.svg",
                "/vite.svg",
                "/manifest.webmanifest",
                "/robots.txt",
                "/docs",
                "/redoc",
                "/openapi.json",
                "/api/v1/docs",
                "/api/v1/redoc",
                "/api/v1/openapi.json",
                "/api/v1/agents",
                "/login",
                "/register",
                "/reset-password",
                "/forgot-password",
                "/dashboard",
                "/studies",
                # X-62d9107094: the bare "/admin" prefix used to exempt the
                # ENTIRE admin API — including the CUA kill-switch routes —
                # from the ABAC layer. Only the admin endpoints that enforce
                # their own in-handler auth and are NOT covered by an ABAC
                # action mapping stay public here (exact prefixes, never the
                # whole "/admin" tree). The kill-switch routes are now subject
                # to ABAC (resolve_action maps them to kill_switch_* actions
                # with role policies; the service API key is explicitly
                # allowlisted for them in is_api_key_allowed).
                "/admin/cua/rollback",
                "/admin/cua/audit-log",
                "/admin/users",
                "/advanced",
                "/assistant",
                "/chat",
                "/reports",
                "/settings",
                "/grid-editor",
                "/projects",
                "/etap",
                "/gis",
                "/scada",
                "/digital-twin",
                "/logs",
                "/diagnostics",
                "/data-import",
                "/data-export",
                "/templates",
                "/component-library",
                "/asset-library",
            }
        )
        app.add_middleware(ABACMiddleware, public_paths=all_public)
        logger.info("✅ ABACMiddleware registered with canonical public paths")
    except ImportError as exc:
        logger.error("❌ ABACMiddleware not available: %s", exc)
        if _is_hardened_environment():
            raise RuntimeError(f"ABAC middleware not available in production/staging: {exc}") from exc
    except Exception as exc:
        logger.error("❌ Failed to register ABACMiddleware: %s", exc)
        if _is_hardened_environment():
            raise RuntimeError(f"ABAC middleware registration failed in production/staging: {exc}") from exc


def _verify_production_middleware(
    middleware_names: list[str], rasp_enabled: bool, abac_enabled: bool
) -> None:
    if not _is_hardened_environment():
        return
    required = []
    if rasp_enabled:
        required.append("RASPMiddleware")
    if abac_enabled:
        required.append("ABACMiddleware")

    for req in required:
        if req not in middleware_names:
            raise RuntimeError(
                f"Required middleware {req} is not registered in production/staging. "
                f"Registered: {middleware_names}"
            )

    logger.info("✅ All required production/staging middleware verified")


# ─── Install Function ─────────────────────────────────────────────


def install_security_middleware(app: Any) -> None:
    """
    تسجيل كل middleware الأمني على FastAPI app.

    Environment variables:
        RASP_ENABLED: "true" (default) — تفعيل RASP
        ABAC_ENABLED: "true" (default) — تفعيل ABAC
    """
    rasp_enabled = os.environ.get("RASP_ENABLED", "true").lower() == "true"
    abac_enabled = os.environ.get("ABAC_ENABLED", "true").lower() == "true"
    if _is_hardened_environment():
        # In hardened environments (production, staging), RASP and ABAC cannot be disabled via config
        rasp_enabled = True
        abac_enabled = True

    _register_rasp_middleware(app, rasp_enabled)
    _register_abac_middleware(app, abac_enabled)

    middleware_names = [m.cls.__name__ for m in app.user_middleware]
    logger.info("🛡️ Total middleware registered: %d", len(middleware_names))
    _verify_production_middleware(middleware_names, rasp_enabled, abac_enabled)


def verify_security_wiring(app: Any) -> dict[str, Any]:
    """
    التحقق من أن كل middleware الأمني مسجَّل بالترتيب الصحيح.

    Returns:
        dict mapping middleware name → is_registered + total count + cors_outermost.
    """
    middleware_names = [m.cls.__name__ for m in app.user_middleware]
    cors_present = "CORSMiddleware" in middleware_names
    abac_present = "ABACMiddleware" in middleware_names
    rasp_present = "RASPMiddleware" in middleware_names

    # In Starlette, user_middleware is stored in reverse execution order (insert(0)).
    # Lower index means added later, thus executed first on inbound requests (outermost).
    cors_outermost = False
    if cors_present:
        cors_idx = middleware_names.index("CORSMiddleware")
        abac_ok = (not abac_present) or (cors_idx < middleware_names.index("ABACMiddleware"))
        rasp_ok = (not rasp_present) or (cors_idx < middleware_names.index("RASPMiddleware"))
        cors_outermost = abac_ok and rasp_ok

    result = {
        "RASPMiddleware": rasp_present,
        "ABACMiddleware": abac_present,
        "BodySizeLimitMiddleware": any("BodySize" in name for name in middleware_names),
        "CORSMiddleware": cors_present,
        "cors_outermost": cors_outermost,
        "total_count": len(middleware_names),
        "all_names": middleware_names,
    }

    if _is_hardened_environment():
        if not cors_present:
            raise RuntimeError(f"CORSMiddleware is required in production/staging but missing: {middleware_names}")
        if not rasp_present:
            raise RuntimeError(f"RASPMiddleware is required in production/staging but missing: {middleware_names}")
        if not abac_present:
            raise RuntimeError(f"ABACMiddleware is required in production/staging but missing: {middleware_names}")
        if not cors_outermost:
            raise RuntimeError(f"CORSMiddleware must be the outermost layer wrapping ABAC and RASP: {middleware_names}")

    return result


__all__ = [
    "install_security_middleware",
    "verify_security_wiring",
    "RASPMiddleware",
]
