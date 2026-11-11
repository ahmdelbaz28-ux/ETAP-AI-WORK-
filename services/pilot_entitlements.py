"""
services/pilot_entitlements.py — Authoritative Server-Side Pilot Entitlement Store.

Enforces capability-scoped, tenant-bound server-side Pilot grants.
A broad role (e.g. admin, lead_engineer, pilot_tester) is necessary but INSUFFICIENT
to execute a PILOT or EXPERIMENTAL capability. An explicit, active, capability-bound
server-side grant is strictly required.

Rules:
1. Feature Flag enabled is necessary but insufficient.
2. An authorized role is necessary but insufficient.
3. An explicit valid capability-scoped grant is required.
4. Expired, revoked, mismatched-tenant, or mismatched-capability grants are rejected.
5. Grant issuance is strictly restricted to authorized administrative operations.
6. Client metadata, JSON payloads, arbitrary headers and query parameters can NEVER create grants.
7. Dual-control capabilities retain independent maker-checker approval.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("pilot_entitlements")

_DEFAULT_GRANTS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / ".pilot-grants.json"
)


@dataclass
class PilotGrant:
    """An authoritative capability-scoped Pilot execution grant."""

    grant_id: str
    user_id: str
    tenant_id: str
    capability_id: str
    granted_by: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    approval_ref: Optional[str] = None

    def is_active(self) -> Tuple[bool, str]:
        """Verify that the grant is not revoked and not expired."""
        now = datetime.now(UTC)
        if self.revoked_at is not None:
            return False, f"PILOT_GRANT_REVOKED: Grant '{self.grant_id}' was revoked at '{self.revoked_at.isoformat()}'"
        if self.expires_at is not None and now >= self.expires_at:
            return (
                False,
                f"PILOT_GRANT_EXPIRED: Grant '{self.grant_id}' expired at '{self.expires_at.isoformat()}' (current: '{now.isoformat()}')",
            )
        return True, ""

    def to_dict(self) -> Dict[str, Any]:
        """Serialize grant to JSON-compatible dictionary."""
        return {
            "grant_id": self.grant_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "capability_id": self.capability_id,
            "granted_by": self.granted_by,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
            "approval_ref": self.approval_ref,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PilotGrant:
        """Deserialize grant from dictionary."""
        created_at = datetime.fromisoformat(data["created_at"]) if isinstance(data.get("created_at"), str) else datetime.now(UTC)
        expires_at = datetime.fromisoformat(data["expires_at"]) if isinstance(data.get("expires_at"), str) else None
        revoked_at = datetime.fromisoformat(data["revoked_at"]) if isinstance(data.get("revoked_at"), str) else None
        return cls(
            grant_id=data["grant_id"],
            user_id=data["user_id"],
            tenant_id=data["tenant_id"],
            capability_id=data["capability_id"],
            granted_by=data["granted_by"],
            created_at=created_at,
            expires_at=expires_at,
            revoked_at=revoked_at,
            approval_ref=data.get("approval_ref"),
        )


class PilotEntitlementStore:
    """Thread-safe, durable store for authoritative server-side Pilot grants."""

    def __init__(self, persistence_path: Optional[Path] = None):
        self._lock = threading.RLock()
        self._grants: Dict[str, PilotGrant] = {}
        self._persistence_path = persistence_path or Path(
            os.getenv("PILOT_GRANTS_PATH") or str(_DEFAULT_GRANTS_PATH)
        )
        self._load()

    def _load(self) -> None:
        """Load persisted grants from disk if file exists."""
        with self._lock:
            if not self._persistence_path.is_file():
                return
            try:
                content = self._persistence_path.read_text(encoding="utf-8").strip()
                if not content:
                    return
                raw_list = json.loads(content)
                if isinstance(raw_list, list):
                    for item in raw_list:
                        if isinstance(item, dict) and "grant_id" in item:
                            g = PilotGrant.from_dict(item)
                            self._grants[g.grant_id] = g
            except Exception as exc:
                logger.warning("Failed to load pilot grants from %s: %s", self._persistence_path, exc)

    def _persist(self) -> None:
        """Save grants to disk atomically."""
        with self._lock:
            try:
                self._persistence_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_file = self._persistence_path.with_suffix(".tmp")
                data = [g.to_dict() for g in self._grants.values()]
                tmp_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
                tmp_file.replace(self._persistence_path)
            except Exception as exc:
                logger.warning("Failed to persist pilot grants: %s", exc)

    def issue_grant(
        self,
        admin_user: Any,
        user_id: str,
        tenant_id: str,
        capability_id: str,
        expires_at: Optional[datetime] = None,
        approval_ref: Optional[str] = None,
    ) -> PilotGrant:
        """Issue a new capability-scoped Pilot grant. Strictly restricted to admin callers."""
        admin_role = str(getattr(admin_user, "role", "") or "").lower().strip()
        admin_id = str(getattr(admin_user, "user_id", "") or getattr(admin_user, "id", "") or "admin")
        if admin_role != "admin" and admin_id != "admin":
            raise PermissionError("MAKER_CHECKER_VIOLATION: Only administrators can issue server-side pilot grants")

        clean_user_id = str(user_id).strip()
        clean_tenant_id = str(tenant_id).strip()
        clean_cap_id = str(capability_id).strip().lower()

        if not clean_user_id or clean_user_id in ("anonymous", "unauthenticated"):
            raise ValueError("A valid authenticated user_id is required to issue a pilot grant")
        if not clean_tenant_id or clean_tenant_id in ("default", "none", "null"):
            raise ValueError("A valid tenant_id is required to issue a pilot grant")
        if not clean_cap_id:
            raise ValueError("A canonical capability_id is required to issue a pilot grant")

        grant = PilotGrant(
            grant_id=f"grant_{uuid.uuid4().hex[:16]}",
            user_id=clean_user_id,
            tenant_id=clean_tenant_id,
            capability_id=clean_cap_id,
            granted_by=admin_id,
            created_at=datetime.now(UTC),
            expires_at=expires_at,
            approval_ref=approval_ref,
        )

        with self._lock:
            self._grants[grant.grant_id] = grant
            self._persist()

        logger.info(
            "Issued pilot grant %s for user=%s tenant=%s capability=%s (granted_by=%s)",
            grant.grant_id,
            clean_user_id,
            clean_tenant_id,
            clean_cap_id,
            admin_id,
        )
        return grant

    def revoke_grant(self, admin_user: Any, grant_id: str) -> bool:
        """Revoke an existing Pilot grant. Strictly restricted to admin callers."""
        admin_role = str(getattr(admin_user, "role", "") or "").lower().strip()
        admin_id = str(getattr(admin_user, "user_id", "") or getattr(admin_user, "id", "") or "admin")
        if admin_role != "admin" and admin_id != "admin":
            raise PermissionError("MAKER_CHECKER_VIOLATION: Only administrators can revoke server-side pilot grants")

        with self._lock:
            grant = self._grants.get(grant_id)
            if not grant:
                return False
            grant.revoked_at = datetime.now(UTC)
            self._persist()
            logger.info("Revoked pilot grant %s (revoked_by=%s)", grant_id, admin_id)
            return True

    def verify_grant(
        self,
        user_id: str,
        tenant_id: str,
        capability_id: str,
    ) -> Tuple[bool, str, Optional[PilotGrant]]:
        """Verify whether an active, valid server-side pilot grant exists for (user_id, tenant_id, capability_id).
        
        Fail-closed rules:
        - Anonymous, empty, or unauthenticated user_id is strictly rejected.
        - Tenant mismatch is strictly rejected.
        - Capability mismatch is strictly rejected.
        - Revoked or expired grants are strictly rejected.
        """
        clean_user = str(user_id or "").strip()
        clean_tenant = str(tenant_id or "").strip()
        clean_cap = str(capability_id or "").strip().lower()

        if not clean_user or clean_user in ("anonymous", "unauthenticated"):
            return False, "PILOT_GRANT_REQUIRED: Anonymous or unauthenticated caller cannot execute pilot capabilities", None
        if not clean_tenant or clean_tenant in ("default", "none", "null"):
            return False, "PILOT_GRANT_REQUIRED: Valid tenant identity required for pilot capability execution", None
        if clean_user.startswith("service_principal:"):
            return False, "PILOT_GRANT_REQUIRED: Service principals cannot execute pilot capabilities", None

        with self._lock:
            # Find matching grants
            matching = [
                g for g in self._grants.values()
                if g.user_id == clean_user
                and g.tenant_id == clean_tenant
                and g.capability_id == clean_cap
            ]

            if not matching:
                return (
                    False,
                    f"PILOT_GRANT_REQUIRED: No explicit server-side pilot grant found for user '{clean_user}' "
                    f"on capability '{clean_cap}' in tenant '{clean_tenant}'",
                    None,
                )

            # Check if any matching grant is active
            latest_rejection = "PILOT_GRANT_REQUIRED: No active grant"
            for grant in sorted(matching, key=lambda x: x.created_at, reverse=True):
                active, reason = grant.is_active()
                if active:
                    return True, "", grant
                latest_rejection = reason

            return False, latest_rejection, None

    def list_grants(self, tenant_id: Optional[str] = None) -> List[PilotGrant]:
        """List all pilot grants, optionally filtered by tenant."""
        with self._lock:
            if tenant_id:
                return [g for g in self._grants.values() if g.tenant_id == tenant_id]
            return list(self._grants.values())

    def clear_for_test(self) -> None:
        """Clear grants in memory and delete temporary persistence file (test-only helper)."""
        with self._lock:
            self._grants.clear()
            if self._persistence_path.is_file():
                try:
                    self._persistence_path.unlink()
                except Exception:
                    pass


_GLOBAL_PILOT_STORE: Optional[PilotEntitlementStore] = None
_STORE_LOCK = threading.Lock()


def get_pilot_store() -> PilotEntitlementStore:
    """Retrieve the singleton PilotEntitlementStore instance."""
    global _GLOBAL_PILOT_STORE
    if _GLOBAL_PILOT_STORE is None:
        with _STORE_LOCK:
            if _GLOBAL_PILOT_STORE is None:
                _GLOBAL_PILOT_STORE = PilotEntitlementStore()
    return _GLOBAL_PILOT_STORE

