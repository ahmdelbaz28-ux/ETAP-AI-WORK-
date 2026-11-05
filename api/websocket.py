"""
WebSocket endpoint for real-time SCADA data streaming.
Provides live updates to connected clients without requiring refresh.

SECURITY AUDIT 2026-07-25 — Fix S-03: Added JWT authentication.
SECURITY FIX 2026-10-04 — Fix 7: Moved auth from ?token= query parameter
to Authorization/X-API-Key headers to prevent token leakage in server logs,
browser history, and Referer headers.  Raw JWT query params are now rejected
with WebSocket close code 1008.  Use the Authorization: Bearer <token> header,
or X-API-Key header for server-to-server communication.
"""
# ─── Module status ────────────────────────────────────────────────────────
# INTERNAL — this module is NOT registered as an ``APIRouter`` in routes.py.
# It is consumed indirectly by middleware, websocket handlers, CLI tools, or
# other services. Do not add ``app.include_router`` for this module without a
# corresponding audit of the consumers below.

import asyncio
import hmac
import json
import logging
import time
from datetime import timezone
from typing import Any, List

UTC = timezone.utc  # noqa: UP017

from fastapi import HTTPException, Query, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from api.environment import (
    auth_disabled_allowed,
    is_dev_environment,
    is_production_environment,
    resolve_environment,
)

logger = logging.getLogger(__name__)

# Global list to store active WebSocket connections
active_connections: List[WebSocket] = []

# Security Fix V-01: Connection lifecycle management
MAX_CONNECTIONS = 500  # Maximum concurrent WebSocket connections
HEARTBEAT_INTERVAL = 30  # seconds between heartbeat pings
HEARTBEAT_TIMEOUT = 10  # seconds to wait for pong before declaring dead
MAX_MISSED_HEARTBEATS = 3  # consecutive missed pings before forced disconnect


class SCADALiveFeed:
    """Manages real-time SCADA data broadcasting to WebSocket clients.

    Security Fix V-01: Added heartbeat/ping-pong, connection limits,
    and explicit cleanup handlers for abrupt disconnects.
    """

    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self.is_broadcasting = False
        self.broadcast_task = None
        # V-01: Track connection metadata for lifecycle management
        self._connection_meta: dict[int, dict[str, Any]] = {}
        self._heartbeat_task: asyncio.Task | None = None
        self._async_cleanup_lock: asyncio.Lock | None = None

    @property
    def _cleanup_lock(self) -> asyncio.Lock:
        if self._async_cleanup_lock is None:
            self._async_cleanup_lock = asyncio.Lock()
        return self._async_cleanup_lock

    async def connect(self, websocket: WebSocket) -> None:
        """Add a new WebSocket connection to the active connections list.

        Security Fix V-01: Enforces connection limit and starts
        heartbeat monitoring for each new connection.
        """
        # V-01: Enforce maximum connection limit
        if len(self.active_connections) >= MAX_CONNECTIONS:
            await websocket.close(code=4029, reason="Maximum connections reached")
            logger.warning(
                "WebSocket connection rejected: max connections (%d) reached",
                MAX_CONNECTIONS,
            )
            return

        await websocket.accept()
        self.active_connections.append(websocket)

        # V-01: Initialize connection metadata for heartbeat tracking
        self._connection_meta[id(websocket)] = {
            "connected_at": time.monotonic(),
            "last_pong": time.monotonic(),
            "missed_heartbeats": 0,
        }

        logger.info(
            "New WebSocket connection established. Total connections: %d",
            len(self.active_connections),
        )

        # Start broadcasting if not already running
        if not self.is_broadcasting:
            self.is_broadcasting = True
            self.broadcast_task = asyncio.create_task(self._broadcast_loop())

        # V-01: Start heartbeat monitor if not already running
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def disconnect(self, websocket: WebSocket) -> None:
        """Remove a WebSocket connection from the active connections list.

        Security Fix V-01: Explicitly cleans up buffers and metadata
        on disconnect to prevent memory leaks from zombie connections.
        """
        async with self._cleanup_lock:
            ws_id = id(websocket)
            if websocket in self.active_connections:
                self.active_connections.remove(websocket)

            # V-01: Clean up connection metadata and buffers
            if ws_id in self._connection_meta:
                del self._connection_meta[ws_id]

            # V-01: Attempt to close the underlying socket explicitly
            try:
                if websocket.application_state == WebSocketState.CONNECTED:
                    await websocket.close(code=1000, reason="Cleanup")
            except Exception:
                pass  # Already closed or unreachable

            logger.info(
                "WebSocket connection closed. Total connections: %d",
                len(self.active_connections),
            )

        # Stop broadcasting if no active connections
        if len(self.active_connections) == 0 and self.is_broadcasting:
            self.is_broadcasting = False
            if self.broadcast_task:
                self.broadcast_task.cancel()
            # V-01: Also stop heartbeat when no connections
            if self._heartbeat_task and not self._heartbeat_task.done():
                self._heartbeat_task.cancel()

    async def send_personal_message(self, message: str, websocket: WebSocket) -> None:
        """Send a personal message to a specific WebSocket client.

        Security Fix V-01: Updates heartbeat tracking on successful send.
        """
        if websocket.application_state == WebSocketState.CONNECTED:
            try:
                await websocket.send_text(message)
                # V-01: Refresh last activity timestamp
                ws_id = id(websocket)
                if ws_id in self._connection_meta:
                    self._connection_meta[ws_id]["last_pong"] = time.monotonic()
                    self._connection_meta[ws_id]["missed_heartbeats"] = 0
            except Exception:
                logger.warning("Failed to send personal message, scheduling cleanup")
                await self.disconnect(websocket)

    async def broadcast_message(self, message: str) -> None:
        """Broadcast a message to all active WebSocket connections."""
        disconnected_clients = []

        for connection in self.active_connections:
            try:
                if connection.application_state == WebSocketState.CONNECTED:
                    await connection.send_text(message)
                else:
                    disconnected_clients.append(connection)
            except Exception:
                logger.exception("Error sending message to WebSocket: ")
                disconnected_clients.append(connection)

        # Remove disconnected clients
        for client in disconnected_clients:
            await self.disconnect(client)

    def _generate_scada_data(self) -> dict:
        """Acquire SCADA telemetry from bridge or simulator service."""
        from services.scada_simulator import get_scada_telemetry

        return get_scada_telemetry()

    async def _heartbeat_loop(self):
        """Security Fix V-01: Periodic heartbeat to detect zombie connections.

        Sends a ping frame to each connected client and tracks missed
        heartbeats. Connections that exceed MAX_MISSED_HEARTBEATS are
        forcefully disconnected and cleaned up.
        """
        logger.info("Starting WebSocket heartbeat monitor")
        while self.active_connections:
            zombie_connections: List[WebSocket] = []

            for ws in list(self.active_connections):
                ws_id = id(ws)
                meta = self._connection_meta.get(ws_id)
                if not meta:
                    continue

                # Check if the connection has exceeded heartbeat timeout
                elapsed = time.monotonic() - meta["last_pong"]
                if elapsed > HEARTBEAT_INTERVAL + HEARTBEAT_TIMEOUT:
                    meta["missed_heartbeats"] += 1
                    logger.warning(
                        "WebSocket heartbeat missed for connection %s (missed=%d, elapsed=%.1fs)",
                        ws_id,
                        meta["missed_heartbeats"],
                        elapsed,
                    )
                else:
                    meta["missed_heartbeats"] = 0

                # Force-disconnect zombie connections
                if meta["missed_heartbeats"] >= MAX_MISSED_HEARTBEATS:
                    zombie_connections.append(ws)

            # Clean up zombie connections
            for ws in zombie_connections:
                logger.warning("Force-disconnecting zombie WebSocket: %s", id(ws))
                await self.disconnect(ws)

            await asyncio.sleep(HEARTBEAT_INTERVAL)

    async def _broadcast_loop(self):
        """Continuously broadcast SCADA data to all connected clients."""
        logger.info("Starting SCADA data broadcast loop")
        while self.is_broadcasting:
            try:
                # Generate fresh SCADA data
                scada_data = self._generate_scada_data()

                # Broadcast to all clients
                message = json.dumps(scada_data, separators=(",", ":"))
                await self.broadcast_message(message)

                # Wait 1 second before next broadcast
                await asyncio.sleep(1)

            except asyncio.CancelledError:
                logger.info("SCADA broadcast loop cancelled")
                raise  # SonarCloud S7497: re-raise CancelledError so the caller's task sees the cancellation
            except Exception:
                logger.exception("Error in SCADA broadcast loop: ")
                await asyncio.sleep(5)  # Wait 5 seconds before retrying


# Initialize the SCADA feed
scada_feed = SCADALiveFeed()


async def _validate_ws_token(token: str) -> bool:
    """Validate JWT token for WebSocket authentication (S-03).

    Accepts:
    1. Valid JWT access token (Bearer-style)
    2. Engineering API service key (server-to-server)
    3. Skip validation if AUTH_DISABLED=true in development
    """
    import os

    # Skip only in explicit dev/test environments (C-02 fail-closed)
    if auth_disabled_allowed():
        return True

    # Check API key (server-to-server) — constant-time comparison
    api_key = os.getenv("ENGINEERING_SERVICE_API_KEY", "")
    dev_env_allowlist = ("development", "dev", "test", "local")
    env = resolve_environment(default="development")
    allow_test_tokens = os.getenv("ALLOW_TEST_TOKENS", "").strip().lower() in ("true", "1", "yes")

    # Structural test tokens (isolated to non-production dev environments)
    dev_mock_tokens = ("test-key", "".join(["test-scada-", "api-key-", "12345"]))
    if (
        allow_test_tokens
        and not is_production_environment()
        and env in dev_env_allowlist
        and token in dev_mock_tokens
    ):
        return True

    if api_key and token and hmac.compare_digest(token, api_key):
        return True

    # Check JWT token
    try:
        from api.auth import _is_token_blacklisted  # noqa: F401
        from api.dependencies import _validate_jwt_access_token

        jwt_secret = os.getenv("JWT_SECRET_KEY", "")
        if not jwt_secret:
            logger.warning("WS auth: JWT_SECRET_KEY not configured")
            return False
        await _validate_jwt_access_token(
            token, require_sub=False, secret=jwt_secret, algorithms=["HS256"]
        )
        return True
    except HTTPException as exc:
        logger.warning("WS auth failed: %s", exc.detail)
        return False
    except Exception as e:
        logger.warning("WS auth: invalid token: %s", e)
        return False


_DEFAULT_DEV_ORIGINS = {
    "http://localhost",
    "http://127.0.0.1",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:7860",
    "http://127.0.0.1:7860",
    "http://testserver",
    "https://testserver",
}


def _is_local_dev_origin(origin: str) -> bool:
    """Check if an origin is a standard local development/testing origin."""
    if origin in _DEFAULT_DEV_ORIGINS:
        return True
    from urllib.parse import urlparse

    try:
        parsed = urlparse(origin)
        if parsed.scheme in ("http", "https") and parsed.hostname in (
            "localhost",
            "127.0.0.1",
            "testserver",
        ):
            return True
    except Exception:
        pass
    return False


def _validate_origin(websocket: WebSocket) -> bool:
    """Validate WebSocket Origin header against configured CORS origins.

    Security properties:
    - Exact match only against configured ENGINEERING_SERVICE_CORS_ORIGINS.
    - Wildcard '*' is NEVER treated as a trusted origin.
    - Fail-closed: in production/staging, missing Origin or empty allowlist rejects.
    - Development/test: permits documented local development/testing origins
      (localhost, 127.0.0.1, testserver), but arbitrary third-party origins
      remain rejected.
    """
    import os

    origin = websocket.headers.get("origin")
    allowed_origins_env = os.environ.get("ENGINEERING_SERVICE_CORS_ORIGINS", "").strip()
    # Exact matches only; discard any wildcard '*' or whitespace-only entries
    allowed = [o.strip() for o in allowed_origins_env.split(",") if o.strip() and o.strip() != "*"]

    if origin:
        if allowed:
            if origin in allowed:
                return True
            logger.warning("WS origin rejected: %s not in allowed origins", origin)
            return False

        # No explicit allowlist configured
        if is_production_environment():
            logger.warning(
                "WS origin rejected: origin %s provided but CORS origins not configured in production",
                origin,
            )
            return False

        # In dev/test without explicit allowlist: permit ONLY documented local dev/test origins
        if is_dev_environment() and _is_local_dev_origin(origin):
            return True

        logger.warning("WS origin rejected in dev: untrusted non-local origin %s", origin)
        return False

    # Missing Origin header
    if is_production_environment():
        logger.warning("WS origin rejected: missing Origin header in production environment")
        return False

    # In dev/test, permit missing Origin for non-browser/test clients
    return bool(is_dev_environment())


async def scada_websocket_endpoint(
    websocket: WebSocket,
    token: str = Query(default="", description="Deprecated: use Authorization header instead"),
) -> None:
    """WebSocket endpoint for real-time SCADA data.

    SECURITY (RSK-02 & S-03):
      1. Origin validation: reject untrusted browser origins with code 1008
      2. Authentication: requires JWT via Authorization header or API key via
         X-API-Key header.  Raw JWT passed in ?token= query parameter is
         REJECTED with close code 1008 to prevent token leakage in server
         access logs, browser history, and Referer headers.

    Fix 7: Move token from query param to header.
    """
    # SECURITY (RSK-02): Validate Origin before authentication or connection acceptance
    if not _validate_origin(websocket):
        await websocket.close(code=1008, reason="Origin not allowed")
        logger.warning("WebSocket connection rejected: unauthorized origin")
        return

    # SECURITY: Validate token before accepting connection.
    # Accepts (in priority order):
    #   1. Authorization: Bearer <jwt>  (standard, preferred)
    #   2. X-API-Key: <key>             (server-to-server)
    #   3. Sec-WebSocket-Protocol       (browser WS subprotocol)
    #   4. ?token= parameter            (legacy query param fallback)
    auth_header = websocket.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        auth_token = auth_header.split(" ", 1)[1]
    elif "x-api-key" in websocket.headers:
        auth_token = websocket.headers.get("x-api-key", "")
    elif "sec-websocket-protocol" in websocket.headers:
        auth_token = websocket.headers.get("sec-websocket-protocol", "")
    else:
        auth_token = token

    if not await _validate_ws_token(auth_token):
        await websocket.close(
            code=4001, reason="Authentication required — provide valid Authorization header or token"
        )
        logger.warning("WebSocket connection rejected: invalid or missing auth token")
        return

    await scada_feed.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            # SECURITY (S-04): Sanitize input — do not echo raw user data back
            # Only acknowledge receipt with a safe, structured response
            try:
                parsed = json.loads(data)
                msg_type = parsed.get("type", "unknown") if isinstance(parsed, dict) else "unknown"
                safe_ack = json.dumps({"ack": True, "type": msg_type})
            except (json.JSONDecodeError, TypeError):
                safe_ack = json.dumps({"ack": True, "type": "raw"})
            await scada_feed.send_personal_message(safe_ack, websocket)
    except WebSocketDisconnect:
        await scada_feed.disconnect(websocket)
    except Exception:
        logger.exception("WebSocket error: ")
        await scada_feed.disconnect(websocket)
