"""Strict Fail-Closed CORS Middleware for AhmedETAP.

Replaces Starlette's default CORSMiddleware behavior where
``allow_credentials=True`` emits ``Access-Control-Allow-Credentials: true``
even for disallowed origins, and guarantees zero arbitrary origin reflection.

Invariants:
- Wildcard ``*`` and regex patterns are never allowed.
- Disallowed origins receive HTTP 403 on preflight with zero ``Access-Control-Allow-*``
  headers, and zero ``Access-Control-Allow-*`` headers on regular requests.
- Requests with no ``Origin`` header receive zero ``Access-Control-Allow-*`` headers.
- Allowlisted origins receive exact ``Access-Control-Allow-Origin: <origin>``
  and ``Access-Control-Allow-Credentials: true`` (if enabled) plus ``Vary: Origin``.
"""

from __future__ import annotations

from typing import Sequence

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.cors import CORSMiddleware as _StarletteCORSMiddleware
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


_CORS_RESPONSE_HEADER_PREFIX = "access-control-allow-"
_CORS_EXPOSE_HEADER = "access-control-expose-headers"


class CORSMiddleware(_StarletteCORSMiddleware):
    """Strict allowlist CORS middleware compatible with ``verify_security_wiring``."""

    def __init__(
        self,
        app: ASGIApp,
        allow_origins: Sequence[str] = (),
        allow_methods: Sequence[str] = ("GET",),
        allow_headers: Sequence[str] = (),
        allow_credentials: bool = False,
        allow_origin_regex: str | None = None,
        allow_private_network: bool = False,
        expose_headers: Sequence[str] = (),
        max_age: int = 600,
    ) -> None:
        if allow_origin_regex is not None:
            raise ValueError("allow_origin_regex is forbidden; use explicit allow_origins list.")

        cleaned_origins: list[str] = []
        for origin in allow_origins:
            norm = (origin or "").strip().rstrip("/")
            if not norm or norm == "*" or "*" in norm:
                continue
            if norm not in cleaned_origins:
                cleaned_origins.append(norm)

        self._strict_origins: frozenset[str] = frozenset(cleaned_origins)
        self.expose_headers = list(expose_headers)

        super().__init__(
            app=app,
            allow_origins=cleaned_origins,
            allow_methods=allow_methods,
            allow_headers=allow_headers,
            allow_credentials=allow_credentials,
            allow_origin_regex=None,
            allow_private_network=allow_private_network,
            expose_headers=expose_headers,
            max_age=max_age,
        )

    def is_allowed_origin(self, origin: str) -> bool:
        norm = (origin or "").strip().rstrip("/")
        return bool(norm) and norm in self._strict_origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is None:
            await self.app(scope, receive, send)
            return

        if not self.is_allowed_origin(origin):
            method = scope.get("method", "")
            if method == "OPTIONS" and "access-control-request-method" in headers:
                resp = PlainTextResponse(
                    "Disallowed CORS origin",
                    status_code=403,
                    headers={"Vary": "Origin"},
                )
                await resp(scope, receive, send)
                return

            async def _strip_cors_send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    raw_headers = MutableHeaders(scope=message)
                    to_delete = [
                        k
                        for k in raw_headers.keys()
                        if k.lower().startswith(_CORS_RESPONSE_HEADER_PREFIX)
                        or k.lower() == _CORS_EXPOSE_HEADER
                    ]
                    for k in to_delete:
                        del raw_headers[k]
                    raw_headers.add_vary_header("Origin")
                await send(message)

            await self.app(scope, receive, _strip_cors_send)
            return

        await super().__call__(scope, receive, send)
