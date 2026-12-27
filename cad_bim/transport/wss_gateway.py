"""cad_bim/transport/wss_gateway.py — Outbound WebSocket gateway for desktop bridges.

Enables desktop agents (AutoCAD / Revit) behind enterprise NATs/Firewalls to establish
an outbound TLS WebSocket connection to the AhmedETAP platform.
Dispatches command envelopes, monitors 30s heartbeats, and receives ACKs.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
from typing import Any, Optional

from fastapi import WebSocket

from cad_bim.cad_models import DesktopCommandEnvelope, DesktopCommandResponse, PairingTokenInfo
from cad_bim.transport.pairing_manager import pairing_manager

logger = logging.getLogger(__name__)


class DesktopConnection:
    """Represents an active desktop bridge connection."""

    def __init__(
        self,
        client_id: str,
        websocket: WebSocket,
        token_info: PairingTokenInfo,
    ) -> None:
        self.client_id = client_id
        self.websocket = websocket
        self.token_info = token_info
        self.tenant_id = token_info.tenant_id
        self.user_id = token_info.user_id
        self.software = token_info.client_software or "AutoCAD"
        self.connected_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.last_heartbeat = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.pending_commands: dict[str, asyncio.Future[DesktopCommandResponse]] = {}

    def update_heartbeat(self) -> None:
        self.last_heartbeat = datetime.datetime.now(datetime.timezone.utc).isoformat()


class WssGateway:
    """Gateway orchestrating WebSocket communication with desktop bridges."""

    def __init__(self, pairing_mgr: Optional[Any] = None) -> None:
        self.pairing_mgr = pairing_mgr or pairing_manager
        # client_id -> DesktopConnection
        self._connections: dict[str, DesktopConnection] = {}
        self._lock = asyncio.Lock()

    def extract_token_before_accept(self, websocket: WebSocket) -> tuple[Optional[str], Optional[str]]:
        """Extract pairing token from headers BEFORE websocket.accept() (Gate N2.1).

        Rejects legacy query-string tokens explicitly. Supports:
        1. ``X-Pairing-Token`` header (primary)
        2. ``Sec-WebSocket-Protocol`` header (fallback, e.g. ``bearer.<token>`` or raw token)

        Returns ``(token, reject_reason)``.
        """
        query_params = getattr(websocket, "query_params", {}) or {}
        if query_params.get("token"):
            logger.warning("WSS rejected connection: legacy pairing token in query string is forbidden")
            return None, "QUERY_STRING_TOKEN_FORBIDDEN"

        headers = getattr(websocket, "headers", {}) or {}
        header_token = headers.get("x-pairing-token") or headers.get("X-Pairing-Token")
        if header_token:
            return header_token.strip(), None

        proto_header = headers.get("sec-websocket-protocol") or headers.get("Sec-WebSocket-Protocol")
        if proto_header:
            parts = [p.strip() for p in proto_header.split(",") if p.strip()]
            for part in parts:
                if part.lower().startswith("bearer."):
                    return part[7:].strip(), None
                if part.startswith("aet_"):
                    return part, None
            if parts:
                return parts[0], None

        return None, "MISSING_PAIRING_TOKEN_HEADER"

    def verify_token_constant_time(self, presented_token: str) -> Optional[PairingTokenInfo]:
        """Validate pairing token via pairing_mgr (SHA-256 + secrets.compare_digest)."""
        if not presented_token:
            return None
        return self.pairing_mgr.validate_token(presented_token)

    async def register(
        self,
        websocket: WebSocket,
        token_str: str,
        client_id: str,
        remote_ip: Optional[str] = None,
    ) -> Optional[DesktopConnection]:
        """Authenticate token and register connected desktop client."""
        token_info = self.verify_token_constant_time(token_str)
        if not token_info:
            logger.warning("WSS rejected connection: invalid or expired pairing token")
            return None

        # Bind token to client
        self.pairing_mgr.bind_client(token_str, client_id, remote_ip)

        conn = DesktopConnection(
            client_id=client_id,
            websocket=websocket,
            token_info=token_info,
        )

        async with self._lock:
            self._connections[client_id] = conn

        logger.info(
            "Registered desktop client id=%s software=%s tenant=%s user=%s",
            client_id,
            conn.software,
            conn.tenant_id,
            conn.user_id,
        )
        return conn

    async def unregister(self, client_id: str) -> None:
        """Unregister a disconnected client."""
        async with self._lock:
            conn = self._connections.pop(client_id, None)
            if conn:
                # Cancel pending futures
                for fut in conn.pending_commands.values():
                    if not fut.done():
                        fut.cancel()
                logger.info("Unregistered desktop client id=%s", client_id)

    async def handle_message(self, client_id: str, raw_text: str) -> Optional[str]:
        """Process incoming JSON message from desktop client."""
        conn = self._connections.get(client_id)
        if not conn:
            return None

        conn.update_heartbeat()

        try:
            data = json.loads(raw_text)
        except Exception:
            # Handle plain ping
            if raw_text.strip() == "ping":
                return json.dumps({"action": "pong", "timestamp": conn.last_heartbeat})
            logger.warning("Malformed message from desktop client %s: %s", client_id, raw_text[:50])
            return None

        msg_type = data.get("action") or data.get("type")
        if msg_type == "ping":
            return json.dumps({
                "action": "pong",
                "client_id": client_id,
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })

        # Check if this is a command ACK/response
        cmd_id = data.get("command_id")
        if cmd_id and cmd_id in conn.pending_commands:
            fut = conn.pending_commands.pop(cmd_id)
            if not fut.done():
                resp = DesktopCommandResponse(
                    command_id=cmd_id,
                    status=data.get("status", "COMPLETED"),
                    entities_processed=data.get("entities_processed", 0),
                    error=data.get("error"),
                    timestamp=data.get("timestamp", datetime.datetime.now(datetime.timezone.utc).isoformat()),
                )
                fut.set_result(resp)
            return json.dumps({"status": "ACK_RECEIVED", "command_id": cmd_id})

        return None

    async def dispatch_command(
        self,
        tenant_id: str,
        envelope: DesktopCommandEnvelope,
        target_client_id: Optional[str] = None,
        timeout_seconds: float = 30.0,
        has_valid_approval: bool = False,
    ) -> DesktopCommandResponse:
        """Dispatch a command envelope to connected desktop client(s).

        Gate T2: Enforces command_registry.json fail-closed BEFORE any send_text:
        - Registry load failure -> reject all dispatch
        - Unknown / forbidden / unimplemented action -> reject
        - expose_to_planner == false when source_kind in ('planner', 'agent') -> reject
        - requires_approval == true without valid approval -> reject
        """
        from cad_bim.contracts.command_registry import CommandContractError, load_command_registry

        def _reject(reason_code: str, detail: str) -> None:
            logger.warning(
                "DISPATCH_REJECTED command_id=%s action=%s reason=%s",
                envelope.command_id,
                envelope.action,
                reason_code,
            )
            raise CommandContractError(f"{reason_code}: {detail}")

        try:
            reg = load_command_registry()
        except Exception as exc:
            _reject("REGISTRY_UNAVAILABLE", f"Command registry failed to load: {exc}")

        if envelope.action in reg.get("forbidden_commands", []):
            _reject("FORBIDDEN", f"Action '{envelope.action}' is permanently forbidden.")

        spec = reg.get("commands", {}).get(envelope.action)
        if spec is None:
            _reject("UNKNOWN_ACTION", f"Action '{envelope.action}' is not in command_registry.json.")

        if not spec.get("implemented", False):
            _reject("NOT_IMPLEMENTED", f"Action '{envelope.action}' is not implemented on desktop bridges.")

        if envelope.source_kind in ("planner", "agent") and not spec.get("expose_to_planner", False):
            _reject("PLANNER_FORBIDDEN", f"Action '{envelope.action}' cannot be invoked by planner/agent.")

        if spec.get("requires_approval", False) and not has_valid_approval:
            _reject("APPROVAL_REQUIRED", f"Action '{envelope.action}' requires server-verified dual-control approval.")

        target_conn: Optional[DesktopConnection] = None

        async with self._lock:
            if target_client_id:
                target_conn = self._connections.get(target_client_id)
                # F-ff91f2b502 (broken-tenant-isolation): an explicit
                # target_client_id must resolve ONLY within the caller's
                # tenant. Forwarding to a desktop agent registered under a
                # different tenant enables cross-tenant command delivery.
                if target_conn is not None and target_conn.tenant_id != tenant_id:
                    _reject(
                        "CROSS_TENANT_TARGET",
                        "Target desktop agent belongs to a different tenant than the caller.",
                    )
            else:
                # Find matching client by tenant and target software
                for conn in self._connections.values():
                    if conn.tenant_id == tenant_id:
                        if (
                            not envelope.target_software
                            or conn.software.lower() == envelope.target_software.lower()
                        ):
                            target_conn = conn
                            break

        if not target_conn:
            raise ConnectionError(
                f"No active desktop agent connected for software '{envelope.target_software}' in tenant '{tenant_id}'."
            )

        loop = asyncio.get_running_loop()
        future: asyncio.Future[DesktopCommandResponse] = loop.create_future()
        target_conn.pending_commands[envelope.command_id] = future

        msg_str = json.dumps(envelope.model_dump())
        await target_conn.websocket.send_text(msg_str)
        logger.info(
            "Dispatched command %s to client %s (%s)",
            envelope.command_id,
            target_conn.client_id,
            envelope.action,
        )

        try:
            response = await asyncio.wait_for(future, timeout=timeout_seconds)
            return response
        except TimeoutError:
            target_conn.pending_commands.pop(envelope.command_id, None)
            raise TimeoutError(
                f"Desktop agent '{target_conn.client_id}' timed out after {timeout_seconds}s on command {envelope.command_id}."
            )

    def get_connected_clients(self, tenant_id: Optional[str] = None) -> list[dict[str, Any]]:
        """List active desktop connections."""
        clients = []
        for conn in self._connections.values():
            if tenant_id and conn.tenant_id != tenant_id:
                continue
            clients.append({
                "client_id": conn.client_id,
                "tenant_id": conn.tenant_id,
                "user_id": conn.user_id,
                "software": conn.software,
                "connected_at": conn.connected_at,
                "last_heartbeat": conn.last_heartbeat,
                "is_alive": True,
            })
        return clients


# Global singleton instance
wss_gateway = WssGateway()
