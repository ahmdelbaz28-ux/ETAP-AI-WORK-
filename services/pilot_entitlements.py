"""services/pilot_entitlements.py — Authoritative Server-Side Pilot Entitlement Store.

Enforces capability-scoped, tenant-bound server-side Pilot grants backed by
persistent database storage. A broad role (e.g. admin, lead_engineer, pilot_tester)
is necessary but INSUFFICIENT to execute a PILOT or EXPERIMENTAL capability. An
explicit, active, capability-bound server-side grant is strictly required.

Rules:
1. Feature Flag enabled is necessary but insufficient.
2. An authorized role is necessary but insufficient.
3. An explicit valid capability-scoped grant is required.
4. Expired, revoked, mismatched-tenant, or mismatched-capability grants are rejected.
5. Grant issuance is strictly restricted to verified administrative callers.
6. Client metadata, JSON payloads, arbitrary headers and query parameters can NEVER create grants.
7. Dual-control capabilities retain independent maker-checker approval.
8. Persistence failure rolls back the transaction and rejects the authorization request.
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base, async_session
from services.study_service import _run_async

logger = logging.getLogger("pilot_entitlements")

MAX_PILOT_GRANT_DAYS = 90


# ---------------------------------------------------------------------------
# SQLAlchemy ORM Model
# ---------------------------------------------------------------------------


class PilotEntitlement(Base):
    """Authoritative persistent record of a capability-scoped Pilot execution grant."""

    __tablename__ = "pilot_entitlements"

    grant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    capability_id: Mapped[str] = mapped_column(String(64), nullable=False)
    granted_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    audit_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="chk_pilot_grant_expiry"),
        CheckConstraint("length(user_id) > 0", name="chk_pilot_grant_user_nonempty"),
        CheckConstraint("length(tenant_id) > 0", name="chk_pilot_grant_tenant_nonempty"),
        CheckConstraint("length(capability_id) > 0", name="chk_pilot_grant_cap_nonempty"),
        UniqueConstraint("approval_ref", name="uq_pilot_entitlements_approval_ref"),
        Index("ix_pilot_entitlements_lookup", "tenant_id", "user_id", "capability_id"),
        Index("ix_pilot_entitlements_expires_at", "expires_at"),
        Index("ix_pilot_entitlements_revoked_at", "revoked_at"),
    )


# ---------------------------------------------------------------------------
# Domain Dataclass
# ---------------------------------------------------------------------------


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
            rev_at = self.revoked_at.replace(tzinfo=UTC) if self.revoked_at.tzinfo is None else self.revoked_at
            return False, f"PILOT_GRANT_REVOKED: Grant '{self.grant_id}' was revoked at '{rev_at.isoformat()}'"
        if self.expires_at is not None:
            exp_at = self.expires_at.replace(tzinfo=UTC) if self.expires_at.tzinfo is None else self.expires_at
            if now >= exp_at:
                return (
                    False,
                    f"PILOT_GRANT_EXPIRED: Grant '{self.grant_id}' expired at '{exp_at.isoformat()}' (current: '{now.isoformat()}')",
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
        created_at = (
            datetime.fromisoformat(data["created_at"])
            if isinstance(data.get("created_at"), str)
            else datetime.now(UTC)
        )
        if created_at and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        expires_at = (
            datetime.fromisoformat(data["expires_at"])
            if isinstance(data.get("expires_at"), str)
            else None
        )
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        revoked_at = (
            datetime.fromisoformat(data["revoked_at"])
            if isinstance(data.get("revoked_at"), str)
            else None
        )
        if revoked_at and revoked_at.tzinfo is None:
            revoked_at = revoked_at.replace(tzinfo=UTC)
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

    @classmethod
    def from_orm(cls, row: PilotEntitlement) -> PilotGrant:
        """Construct from SQLAlchemy ORM entity."""
        created_at = row.created_at
        if created_at is not None and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        expires_at = row.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        revoked_at = row.revoked_at
        if revoked_at is not None and revoked_at.tzinfo is None:
            revoked_at = revoked_at.replace(tzinfo=UTC)

        return cls(
            grant_id=row.grant_id,
            user_id=row.user_id,
            tenant_id=row.tenant_id,
            capability_id=row.capability_id,
            granted_by=row.granted_by,
            created_at=created_at,
            expires_at=expires_at,
            revoked_at=revoked_at,
            approval_ref=row.approval_ref,
        )


# ---------------------------------------------------------------------------
# Authoritative Entitlement Store
# ---------------------------------------------------------------------------


class PilotEntitlementStore:
    """Authoritative, database-backed store for server-side Pilot grants."""

    def __init__(
        self,
        persistence_path: Optional[Any] = None,
        engine: Optional[Any] = None,
        session_factory: Optional[Any] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._async_lock: Optional[Any] = None
        self.persistence_path = persistence_path
        if engine is not None and session_factory is not None:
            self._engine = engine
            self._session_factory = session_factory
        elif persistence_path is not None:
            db_path = str(persistence_path)
            if not db_path.endswith(".db") and not db_path.endswith(".sqlite"):
                db_path = db_path.rsplit(".", 1)[0] + ".db"
            self._engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", echo=False)
            self._session_factory = async_sessionmaker(self._engine, expire_on_commit=False)
        else:
            self._engine = None
            self._session_factory = None
        self._ensure_table_created()

    def _get_async_lock(self):
        if self._async_lock is None:
            import asyncio
            self._async_lock = asyncio.Lock()
        return self._async_lock

    def _get_session(self):
        if self._session_factory is not None:
            return self._session_factory()
        return async_session()

    def _ensure_table_created(self) -> None:
        """Ensure pilot_entitlements and pending_actions tables are initialized in the custom SQLite database."""
        if self._engine is None or self.persistence_path is None:
            # Table initialization for global or injected engine is handled by init_db() or Alembic migrations
            return
        try:
            from api.approvals import PendingAction

            async def _init_table():
                async with self._engine.begin() as conn:
                    await conn.run_sync(
                        lambda sync_conn: Base.metadata.create_all(
                            sync_conn, tables=[PilotEntitlement.__table__, PendingAction.__table__]
                        )
                    )

            _run_async(_init_table())
        except Exception as exc:
            logger.debug("Pilot entitlements table initialization check: %s", exc)

    async def issue_grant_async(
        self,
        admin_user: Any,
        user_id: str,
        tenant_id: str,
        capability_id: str,
        expires_at: Optional[datetime] = None,
        approval_ref: Optional[str] = None,
        audit_metadata: Optional[str] = None,
    ) -> PilotGrant:
        """Issue a new capability-scoped Pilot grant asynchronously. Strictly restricted to verified admin callers."""
        admin_role = str(getattr(admin_user, "role", "") or "").lower().strip()
        admin_id = str(getattr(admin_user, "user_id", "") or getattr(admin_user, "id", "") or "").strip()

        if admin_role != "admin":
            raise PermissionError("MAKER_CHECKER_VIOLATION: Only administrators can issue server-side pilot grants")
        if not admin_id or admin_id in ("anonymous", "unauthenticated"):
            raise PermissionError("MAKER_CHECKER_VIOLATION: Verified administrator identity required")

        clean_user_id = str(user_id or "").strip()
        clean_tenant_id = str(tenant_id or "").strip()
        clean_cap_id = str(capability_id or "").strip().lower()

        if not clean_user_id or clean_user_id in ("anonymous", "unauthenticated"):
            raise ValueError("A valid authenticated user_id is required to issue a pilot grant")
        if not clean_tenant_id or clean_tenant_id in ("default", "none", "null"):
            raise ValueError("A valid tenant_id is required to issue a pilot grant")
        if not clean_cap_id:
            raise ValueError("A canonical capability_id is required to issue a pilot grant")

        now = datetime.now(UTC)
        if expires_at is None:
            raise ValueError("Mandatory expires_at is required to issue a pilot grant")
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= now:
            raise ValueError("Grant expiration expires_at must be strictly in the future")
        if expires_at > now + timedelta(days=MAX_PILOT_GRANT_DAYS):
            raise ValueError(f"Grant expiration cannot exceed maximum lifetime of {MAX_PILOT_GRANT_DAYS} days")

        created_at = now

        # Enforce canonical CapabilityRegistry eligibility
        from engine.capability_registry import LifecycleStatus, get_capability_registry

        reg = get_capability_registry()
        try:
            cap_def = reg.get_capability_definition(clean_cap_id)
        except KeyError:
            raise ValueError(f"Capability '{clean_cap_id}' does not exist in canonical CapabilityRegistry")

        cap_lifecycle = (
            cap_def.lifecycle_status.value
            if isinstance(cap_def.lifecycle_status, LifecycleStatus)
            else str(cap_def.lifecycle_status).lower()
        )

        if cap_lifecycle not in ("pilot", "experimental"):
            raise ValueError(
                f"Capability '{clean_cap_id}' with lifecycle status '{cap_lifecycle}' is not eligible for Pilot grants. "
                "Only PILOT or EXPERIMENTAL capabilities can receive Pilot grants."
            )

        if cap_def.production_supported:
            raise ValueError(
                f"Capability '{clean_cap_id}' is certified for production and does not accept Pilot grants."
            )

        if not cap_def.feature_flag:
            raise ValueError(
                f"Capability '{clean_cap_id}' does not have a governing feature flag and cannot receive Pilot grants."
            )

        # Maker-Checker verification for dual_control / maker_checker policies
        clean_approval_ref = str(approval_ref or "").strip() or None
        if cap_def.approval_policy in ("maker_checker", "dual_control") or cap_def.risk_class == "critical":
            if not clean_approval_ref:
                raise PermissionError(
                    f"MAKER_CHECKER_VIOLATION: Capability '{clean_cap_id}' requires dual-control maker-checker approval. "
                    "Missing mandatory approval_ref."
                )

        grant_id = f"grant_{uuid.uuid4().hex[:16]}"
        grant = PilotGrant(
            grant_id=grant_id,
            user_id=clean_user_id,
            tenant_id=clean_tenant_id,
            capability_id=clean_cap_id,
            granted_by=admin_id,
            created_at=created_at,
            expires_at=expires_at,
            approval_ref=clean_approval_ref,
        )

        async def _persist():
            async with self._get_session() as session:
                async with session.begin():
                    if (
                        clean_approval_ref is not None
                        or cap_def.approval_policy in ("maker_checker", "dual_control")
                        or cap_def.risk_class == "critical"
                    ):
                        import hmac

                        from sqlalchemy import select, update

                        from api.approvals import PendingAction, compute_args_hash

                        # Row-level locking on PendingAction row inside this transaction
                        stmt = select(PendingAction).where(PendingAction.id == clean_approval_ref).with_for_update()
                        res = await session.execute(stmt)
                        action = res.scalar_one_or_none()
                        if not action:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' not found in pending_actions store."
                            )

                        # 1. Single-use consumption & status check
                        if action.status == "completed":
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has already been consumed."
                            )
                        if action.status != "approved":
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has status '{action.status}', must be 'approved'."
                            )

                        # 2. Expiration check
                        act_exp = action.expires_at
                        if act_exp is not None:
                            if act_exp.tzinfo is None:
                                act_exp = act_exp.replace(tzinfo=UTC)
                            if act_exp <= now:
                                raise PermissionError(
                                    f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' expired at {act_exp.isoformat()}."
                                )

                        # 3. Tenant matching & isolation
                        action_tenant = str(action.tenant_id or "").strip()
                        if not action_tenant or action_tenant != clean_tenant_id:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' tenant '{action_tenant}' "
                                f"does not match grant tenant '{clean_tenant_id}'."
                            )

                        # 4. Args integrity and canonical hash verification
                        if not action.args or not isinstance(action.args, dict):
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has missing or malformed approval arguments."
                            )

                        computed_hash = compute_args_hash(action.args)
                        if not action.args_hash or not hmac.compare_digest(action.args_hash, computed_hash):
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' args_hash integrity check failed "
                                f"(expected={action.args_hash}, computed={computed_hash}). Arguments may have been tampered with."
                            )

                        action_args = action.args

                        # 5. Dedicated approval purpose verification
                        purpose = str(action_args.get("purpose") or "").strip().lower()
                        tool = str(action.tool or "").strip().lower()
                        if purpose != "pilot_entitlement_grant" or tool != "pilot_entitlement_grant":
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has tool='{tool}', purpose='{purpose}'. "
                                "Must be dedicated canonical purpose 'pilot_entitlement_grant'."
                            )

                        # 6. Capability ID binding
                        appr_cap = str(action_args.get("capability_id") or "").strip().lower()
                        if not appr_cap or appr_cap != clean_cap_id:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' was approved for capability '{appr_cap}', "
                                f"cannot be used for capability '{clean_cap_id}'."
                            )

                        # 7. Target user binding
                        appr_user = str(action_args.get("target_user_id") or action_args.get("user_id") or "").strip()
                        if not appr_user or appr_user != clean_user_id:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' was approved for user '{appr_user}', "
                                f"cannot be used for user '{clean_user_id}'."
                            )

                        # 8. Expiration / Duration bound check (mandatory, never skipped)
                        appr_exp_val = action_args.get("expires_at")
                        if not appr_exp_val:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' is missing mandatory approved expiration/duration."
                            )
                        try:
                            if isinstance(appr_exp_val, str):
                                appr_exp = datetime.fromisoformat(appr_exp_val.replace("Z", "+00:00"))
                            elif isinstance(appr_exp_val, (int, float)):
                                appr_exp = datetime.fromtimestamp(float(appr_exp_val), tz=UTC)
                            elif isinstance(appr_exp_val, datetime):
                                appr_exp = appr_exp_val
                            else:
                                raise ValueError(f"Invalid type {type(appr_exp_val)}")
                            if appr_exp.tzinfo is None:
                                appr_exp = appr_exp.replace(tzinfo=UTC)
                        except Exception as parse_err:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has malformed approved expires_at: {parse_err}"
                            )

                        if expires_at > appr_exp:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Requested grant expiration {expires_at.isoformat()} "
                                f"exceeds approved expiration {appr_exp.isoformat()}."
                            )

                        # 9. Maker-Checker distinct identity enforcement (no self-approval)
                        req_user = str(action.requested_by_user_id or "").strip()
                        dec_user = str(action.decided_by_user_id or "").strip()
                        if not req_user or req_user in ("anonymous", "unauthenticated"):
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' lacks authenticated requester identity."
                            )
                        if not dec_user or dec_user in ("anonymous", "unauthenticated"):
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' lacks deciding user identity."
                            )
                        if req_user == dec_user:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Self-approval detected on approval reference '{clean_approval_ref}' "
                                f"(requested_by={req_user}, decided_by={dec_user}). Dual-control strictly prohibits self-approval."
                            )

                        # 10. Approver role authorization
                        dec_role = str(action.decided_by_role or "").lower().strip()
                        if dec_role != "admin":
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' was approved by role '{dec_role}', "
                                "must be approved by 'admin'."
                            )

                        # 11. Atomic database-level conditional update inside same transaction
                        update_stmt = (
                            update(PendingAction)
                            .where(
                                PendingAction.id == clean_approval_ref,
                                PendingAction.status == "approved",
                                PendingAction.args_hash == action.args_hash,
                            )
                            .values(
                                status="completed",
                                resolved_at=now,
                            )
                        )
                        update_res = await session.execute(update_stmt)
                        if update_res.rowcount != 1:
                            raise PermissionError(
                                f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has already been consumed."
                            )
                        action.status = "completed"
                        action.resolved_at = now

                    record = PilotEntitlement(
                        grant_id=grant.grant_id,
                        user_id=grant.user_id,
                        tenant_id=grant.tenant_id,
                        capability_id=grant.capability_id,
                        granted_by=grant.granted_by,
                        created_at=grant.created_at,
                        expires_at=grant.expires_at,
                        revoked_at=grant.revoked_at,
                        approval_ref=grant.approval_ref,
                        audit_metadata=audit_metadata,
                    )
                    session.add(record)

        try:
            await _persist()
        except (ValueError, PermissionError):
            raise
        except Exception as exc:
            err_str = str(exc)
            if "uq_pilot_entitlements_approval_ref" in err_str or ("unique" in err_str.lower() and "approval_ref" in err_str.lower()):
                raise PermissionError(
                    f"MAKER_CHECKER_VIOLATION: Approval reference '{clean_approval_ref}' has already been consumed."
                ) from exc
            logger.error("Failed to persist pilot grant to database: %s", exc)
            raise RuntimeError(f"PILOT_GRANT_PERSISTENCE_FAILED: Database transaction failed: {exc}") from exc

        logger.info(
            "Issued pilot grant %s for user=%s tenant=%s capability=%s (granted_by=%s, expires_at=%s)",
            grant.grant_id,
            clean_user_id,
            clean_tenant_id,
            clean_cap_id,
            admin_id,
            expires_at.isoformat(),
        )
        return grant

    def issue_grant(
        self,
        admin_user: Any,
        user_id: str,
        tenant_id: str,
        capability_id: str,
        expires_at: Optional[datetime] = None,
        approval_ref: Optional[str] = None,
        audit_metadata: Optional[str] = None,
    ) -> PilotGrant:
        """Issue a new capability-scoped Pilot grant synchronously. Strictly restricted to verified admin callers."""
        return _run_async(
            self.issue_grant_async(
                admin_user=admin_user,
                user_id=user_id,
                tenant_id=tenant_id,
                capability_id=capability_id,
                expires_at=expires_at,
                approval_ref=approval_ref,
                audit_metadata=audit_metadata,
            )
        )

    def revoke_grant(
        self,
        admin_user: Any,
        grant_id: str,
        audit_reason: str = "",
        reason: str = "",
    ) -> bool:
        """Revoke an existing Pilot grant. Strictly restricted to verified admin callers."""
        effective_reason = audit_reason or reason
        admin_role = str(getattr(admin_user, "role", "") or "").lower().strip()
        admin_id = str(getattr(admin_user, "user_id", "") or getattr(admin_user, "id", "") or "").strip()

        if admin_role != "admin":
            raise PermissionError("MAKER_CHECKER_VIOLATION: Only administrators can revoke server-side pilot grants")
        if not admin_id or admin_id in ("anonymous", "unauthenticated"):
            raise PermissionError("MAKER_CHECKER_VIOLATION: Verified administrator identity required")

        clean_grant_id = str(grant_id or "").strip()
        if not clean_grant_id:
            return False

        now = datetime.now(UTC)

        async def _revoke() -> bool:
            async with self._get_session() as session:
                async with session.begin():
                    stmt = select(PilotEntitlement).where(
                        PilotEntitlement.grant_id == clean_grant_id,
                        PilotEntitlement.revoked_at.is_(None),
                    )
                    res = await session.execute(stmt)
                    record = res.scalar_one_or_none()
                    if not record:
                        return False
                    record.revoked_at = now
                    record.audit_metadata = f"{record.audit_metadata or ''}; Revoked by {admin_id}: {effective_reason}".strip("; ")
                    return True

        try:
            success = _run_async(_revoke())
        except Exception as exc:
            logger.error("Failed to revoke pilot grant in database: %s", exc)
            raise RuntimeError(f"PILOT_GRANT_REVOCATION_FAILED: Database transaction failed: {exc}") from exc

        if success:
            logger.info("Revoked pilot grant %s by admin=%s", clean_grant_id, admin_id)
        return success

    def list_grants(
        self,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        capability_id: Optional[str] = None,
    ) -> List[PilotGrant]:
        """List pilot grants matching optional filters."""
        async def _query() -> List[PilotEntitlement]:
            async with self._get_session() as session:
                stmt = select(PilotEntitlement)
                if tenant_id:
                    stmt = stmt.where(PilotEntitlement.tenant_id == tenant_id)
                if user_id:
                    stmt = stmt.where(PilotEntitlement.user_id == user_id)
                if capability_id:
                    stmt = stmt.where(PilotEntitlement.capability_id == capability_id.lower())
                stmt = stmt.order_by(PilotEntitlement.created_at.desc())
                res = await session.execute(stmt)
                return list(res.scalars().all())

        try:
            records = _run_async(_query())
            return [PilotGrant.from_orm(r) for r in records]
        except Exception as exc:
            logger.error("Failed to list pilot grants from database: %s", exc)
            raise RuntimeError(f"PILOT_GRANT_STORE_UNAVAILABLE: Database query failed: {exc}") from exc

    def verify_grant(
        self, user_id: str, tenant_id: str, capability_id: str
    ) -> Tuple[bool, str, Optional[PilotGrant]]:
        """Verify if a caller holds an active, unexpired, unrevoked Pilot grant for a capability."""
        clean_user_id = str(user_id or "").strip()
        clean_tenant_id = str(tenant_id or "").strip()
        clean_cap_id = str(capability_id or "").strip().lower()

        if not clean_user_id or clean_user_id in ("anonymous", "unauthenticated"):
            return False, "PILOT_GRANT_REQUIRED: Authenticated user_id is required", None
        if not clean_tenant_id or clean_tenant_id in ("default", "none", "null"):
            return False, "PILOT_GRANT_REQUIRED: Valid tenant_id is required", None
        if not clean_cap_id:
            return False, "PILOT_GRANT_REQUIRED: Valid capability_id is required", None

        async def _query() -> List[PilotEntitlement]:
            async with self._get_session() as session:
                stmt = select(PilotEntitlement).where(
                    PilotEntitlement.tenant_id == clean_tenant_id,
                    PilotEntitlement.user_id == clean_user_id,
                    PilotEntitlement.capability_id == clean_cap_id,
                ).order_by(PilotEntitlement.created_at.desc())
                res = await session.execute(stmt)
                return list(res.scalars().all())

        try:
            records = _run_async(_query())
        except Exception as exc:
            logger.error("Database query failed while verifying pilot grant: %s", exc)
            return False, f"PILOT_GRANT_STORE_UNAVAILABLE: Database error: {exc}", None

        if not records:
            # Check if there is a grant for another tenant (cross-tenant rejection)
            async def _check_other_tenant() -> bool:
                async with self._get_session() as session:
                    stmt = select(PilotEntitlement).where(
                        PilotEntitlement.user_id == clean_user_id,
                        PilotEntitlement.capability_id == clean_cap_id,
                    )
                    res = await session.execute(stmt)
                    return res.scalar_one_or_none() is not None

            try:
                if _run_async(_check_other_tenant()):
                    return (
                        False,
                        f"PILOT_GRANT_TENANT_MISMATCH: Grant found for user '{clean_user_id}' but not in tenant '{clean_tenant_id}'. No active pilot grant found for this tenant.",
                        None,
                    )
            except Exception:
                pass

            return (
                False,
                f"PILOT_GRANT_REQUIRED: Capability '{clean_cap_id}' is in PILOT status and requires an explicit server-side grant for user '{clean_user_id}' in tenant '{clean_tenant_id}'. No active pilot grant found.",
                None,
            )

        # Check records for an active one, or return specific reason
        revoked_msg = ""
        expired_msg = ""

        for rec in records:
            grant = PilotGrant.from_orm(rec)
            is_active, active_msg = grant.is_active()
            if is_active:
                return True, "", grant
            if "REVOKED" in active_msg and not revoked_msg:
                revoked_msg = active_msg
            elif "EXPIRED" in active_msg and not expired_msg:
                expired_msg = active_msg

        return False, revoked_msg or expired_msg or "PILOT_GRANT_INACTIVE", None


# ---------------------------------------------------------------------------
# Global Singleton
# ---------------------------------------------------------------------------

_PILOT_STORE: Optional[PilotEntitlementStore] = None
_STORE_LOCK = threading.Lock()


def get_pilot_store() -> PilotEntitlementStore:
    """Retrieve the authoritative PilotEntitlementStore singleton."""
    global _PILOT_STORE
    if _PILOT_STORE is None:
        with _STORE_LOCK:
            if _PILOT_STORE is None:
                _PILOT_STORE = PilotEntitlementStore()
    return _PILOT_STORE
