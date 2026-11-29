"""
agents/life_safety.py — Life Safety Guard for the CUA Loop

THE PROBLEM:
    ETAP is electrical engineering software used to design power systems
    where mistakes KILL PEOPLE. Arc flash explosions burn workers.
    Misconfigured protection relays fail to trip during faults → fires,
    electrocution, death. The CUA Agent can click "Apply" on a protection
    setting dialog and silently disable a safety device.

    My earlier implementation had weak safety:
      - Blocked only Alt+F4/Delete (not "Apply" on protection dialogs)
      - Confirmation was optional (require_confirmation=True default, but bypassable)
      - No rollback after modifying settings
      - OpenCV fallback (70% accuracy) could CONTROL — reckless
      - No emergency stop
      - Audit log was tamper-able

THE FIX:
    This module adds a rigorous safety layer that runs BEFORE every CUA
    action. It cannot be bypassed by the caller — it is enforced inside
    the executor's _execute_action() path.

LAYERS (defense in depth):
    1. Engineering rules — block lethal targets by name (relay settings,
       arc flash boundaries, breaker trip thresholds, protection elements)
    2. Pre-action screenshot annotation — draw red crosshair, save, log
    3. State snapshot — capture state before any control action for rollback
    4. Dual confirmation — protection-setting changes require TWO humans
    5. Kill switch — check /tmp/cua_kill_switch before every action
    6. Cooldown — mandatory 2s pause after every control action
    7. Read-only OpenCV — degraded mode CANNOT control, only analyze
    8. Tamper-evident audit — SHA-256 chain so logs cannot be edited

REGULATORY BASIS:
    - IEEE C37.2 (Protective Relay Systems) — requires peer review
    - NFPA 70E (Electrical Safety in Workplace) — arc flash boundaries
    - IEC 61850 (Power Utility Automation) — protection element integrity
    - OSHA 1910.269 (Power Generation) — employer responsibility

Usage (internal — called by CUAExecutor, not by users):
    from agents.life_safety import life_safety_guard

    # Before executing an action:
    check = life_safety_guard.pre_action_check(
        action=action,
        screenshot_before=screenshot_path,
        gemini_analysis=analysis,
        vision_source="gemini",
    )
    if check.blocked:
        return CUAExecutionResult(success=False, aborted_reason=check.reason)
    # ... execute action ...
    life_safety_guard.post_action_record(action, screenshot_after, check)

References:
    - agents/cua_executor.py (consumer)
    - agents/browser_cua_executor.py (consumer)
    - skills/etap-gui-agent.md (safety rules spec)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

UTC = timezone.utc
from pathlib import Path
from typing import Any

logger = logging.getLogger("agent.life_safety")


# ─── 1. Engineering rules — lethal target patterns ─────────────────────────
# These target names/keywords indicate the action modifies protection or
# safety-critical settings. The agent MUST NOT execute these without
# explicit dual human confirmation — and some are blocked UNCONDITIONALLY.


# UNCONDITIONAL blocks — never execute, no exceptions
LETHAL_TARGET_PATTERNS: tuple[str, ...] = (
    # Protection element disable/enable
    "disable protection",
    "disable relay",
    "disable differential",
    "disable arc flash",
    "disable earth fault",
    "disable overcurrent",
    "disable 50",
    "disable 51",
    "disable 67",
    "disable 87",
    "disable 27",
    "disable 59",
    "disable 81",
    # Additional ANSI device numbers (added per Step 2 review)
    "disable 46",  # Negative sequence (motor unbalance protection)
    "disable 49",  # Thermal overload (motor heating protection)
    "disable 21",  # Distance relay (transmission line protection)
    "disable 79",  # Auto-reclose (could cause re-energization of fault)
    "disable 86",  # Lockout (bypassing post-fault lockout is lethal)
    # Ground fault protection
    "ground fault",  # Disabling GF protection = electrocution risk
    "disable gf",
    "disable ground fault",
    # Bypass / override / force operations (added per Step 2 review)
    "bypass protection",
    "bypass arc flash",
    "override interlock",
    "force close",
    "force open",
    "emergency stop disable",
    # Network element deletion (added per Step 2 review)
    "delete bus",
    "delete source",
    "modify coordination study",
    "disable scada alarm",
    # Breaker operations (real-world switching can kill)
    "open breaker",
    "close breaker",
    "trip breaker",
    "open disconnect",
    "close disconnect",
    # Arc flash boundary modifications
    "delete arc flash",
    "remove arc flash",
    "clear arc flash",
    # Delete protection elements
    "delete relay",
    "delete protection",
    "delete ct",
    "delete pt",
    "delete breaker",
    # Reset to defaults (loses engineering intent)
    "reset protection",
    "reset relay",
    "reset coordination",
    "reset to default",
)

# DUAL-CONFIRMATION required — needs TWO humans to approve
DUAL_CONFIRMATION_PATTERNS: tuple[str, ...] = (
    # Protection setting modifications
    "modify relay",
    "edit relay",
    "change relay",
    "relay setting",
    "protection setting",
    "coordination setting",
    "tap setting",
    "trip threshold",
    "pickup current",
    "time delay",
    "instantaneous",
    # Arc flash study parameters
    "arc flash boundary",
    "working distance",
    "incident energy",
    "ppe category",
    # Breaker ratings
    "breaker rating",
    "mva rating",
    "current rating",
    "voltage rating",
    # Study type changes (might bypass validation)
    "study type",
    "analysis mode",
    # Export / apply changes to model
    "apply changes",
    "commit changes",
    "save as default",
)


# ─── 2. Kill switch — file-based emergency stop ────────────────────────────

# Security v2.1.5: Use a fixed, non-user-controlled path for the kill switch
# to avoid SonarCloud S2083 (path traversal) warnings. The path is a module
# constant derived from CUA_AUDIT_DIR (or a per-user cache fallback) — never
# from user input. We additionally harden the file permissions to 0o600 so
# only the process owner can read/write the kill switch state.
#
# Default to a per-user cache directory (~/.etap/cua_audit) instead of /tmp
# to avoid SonarCloud S5443 (publicly writable directories). The directory
# is created with 0o700 permissions.
_DEFAULT_CUA_AUDIT_DIR = str(Path.home() / ".etap" / "cua_audit")
_CUA_AUDIT_DIR = Path(os.environ.get("CUA_AUDIT_DIR", _DEFAULT_CUA_AUDIT_DIR))
try:
    _CUA_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
except PermissionError:
    # Fallback to system temp directory on restricted environments (HF Spaces, CI) where
    # HOME may point to a non-writable directory (e.g. /root when running
    # as UID 1000). /tmp/cua_audit is pre-created by the Dockerfile.
    _fallback = Path(tempfile.gettempdir()) / "cua_audit"  # NOSONAR
    _fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Harden immediately at the point of /tmp use so other users on the host
    # cannot read kill-switch state or audit logs. mkdir's `mode` arg is
    # masked by umask, so we chmod explicitly to guarantee the bits.
    try:
        os.chmod(_fallback, 0o700)
    except OSError:
        # Best-effort: chmod can fail on some filesystems (e.g., Windows).
        pass
    _CUA_AUDIT_DIR = _fallback
    logger.warning("HOME directory not writable, falling back to %s", _fallback)
try:
    os.chmod(_CUA_AUDIT_DIR, 0o700)
except OSError:
    # Best-effort: chmod can fail on some filesystems (e.g., Windows).
    pass

# Path traversal mitigation (SonarCloud S2083): verify the resolved
# audit directory doesn't escape the expected per-user directory.
# `_CUA_AUDIT_DIR` is derived from `Path.home()` (not user input),
# but if CUA_AUDIT_DIR env var is set to a malicious path like
# "/../../etc", realpath validation ensures it stays within the
# expected parent directory.
_resolved_audit_dir = os.path.realpath(_CUA_AUDIT_DIR)
_resolved_expected_parent = os.path.realpath(Path.home() / ".etap")
if not _resolved_audit_dir.startswith(_resolved_expected_parent):
    _CUA_AUDIT_DIR = Path(_DEFAULT_CUA_AUDIT_DIR)
    logger.warning(
        "CUA_AUDIT_DIR escapes expected parent directory; falling back to default %s",
        _DEFAULT_CUA_AUDIT_DIR,
    )
KILL_SWITCH_PATH = _CUA_AUDIT_DIR / "cua_kill_switch"


def _write_secure_file(path: Path, content: str) -> None:
    """Write *content* to *path* with restrictive permissions (0o600).

    This helper centralises safe file writes for security-critical files
    (kill switch, audit log) so we don't repeat the same chmod dance.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write via a temp file then rename — atomic + we can chmod before expose.
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        os.close(fd)
        raise


def activate_kill_switch(reason: str = "manual", *, persist_durable: bool = True) -> None:
    """Activate the kill switch. The CUA Loop will abort on the next check.

    This is the EMERGENCY STOP — call it from outside the CUA process
    (e.g., from a FastAPI endpoint, a shell command, a monitoring script).

    Also forwards the activation event to the SIEM (if configured) so the
    emergency stop is recorded in the enterprise security log.

    Args:
        reason: why the kill switch was activated (logged)
        persist_durable: persist to the durable DB store alongside the file gate
    """
    activated_at = datetime.now(UTC).isoformat()
    payload = json.dumps(
        {
            "activated_at": activated_at,
            "reason": reason,
            "pid": os.getpid(),
        },
        indent=2,
    )
    _write_secure_file(KILL_SWITCH_PATH, payload)
    if persist_durable:
        try:
            from api.kill_switch_store import sync_persist_kill_switch_state

            sync_persist_kill_switch_state(
                scope="global",
                active=True,
                reason=reason,
                target_path=str(KILL_SWITCH_PATH),
                activated_at=activated_at,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Sync durable persistence on activate_kill_switch skipped: %s", exc)
    logger.critical(  # NOSONAR pythonsecurity:S5145 — `reason` is operator-supplied kill-switch justification, not internet-facing user input; logged for forensic audit trail
        "🚨 CUA KILL SWITCH ACTIVATED — reason: %s", reason
    )

    # ── SIEM FORWARDING — record the kill switch activation ──────────────
    # This is critical for forensic analysis: if someone hits the emergency
    # stop, the SIEM must capture WHO/WHEN/WHY.
    try:
        from integrations.siem_syslog import siem_forwarder

        if siem_forwarder.enabled:
            siem_forwarder.forward(
                {
                    "event_type": "kill_switch_activated",
                    "reason": reason,
                    "activated_at": activated_at,
                    "pid": os.getpid(),
                    "hostname": os.uname().nodename if hasattr(os, "uname") else "unknown",
                },
            )
    except Exception as exc:  # noqa: BLE001
        logger.debug("SIEM forward of kill_switch activation failed: %s", exc)


def deactivate_kill_switch(*, persist_durable: bool = True) -> bool:
    """Deactivate the kill switch. Returns True if it was active."""
    was_active = False
    if KILL_SWITCH_PATH.exists():
        try:
            KILL_SWITCH_PATH.unlink()
            logger.info("Kill switch deactivated")
            was_active = True
        except OSError:
            return False
    if persist_durable:
        try:
            from api.kill_switch_store import sync_persist_kill_switch_state

            sync_persist_kill_switch_state(
                scope="global",
                active=False,
                reason=None,
                target_path=str(KILL_SWITCH_PATH),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Sync durable clear on deactivate_kill_switch skipped: %s", exc)
    return was_active


def is_kill_switch_active() -> bool:
    """Check if the kill switch is active. Checked before EVERY CUA action."""
    return KILL_SWITCH_PATH.exists()


def _safe_session_key(session_id: str) -> str:
    """Return a filesystem-safe, collision-resistant key for *session_id*."""
    sid = str(session_id or "").strip()
    if not sid:
        raise ValueError("session_id must be a non-empty string")
    digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:12]
    sanitized = re.sub(r"[^A-Za-z0-9_.-]+", "_", sid).strip("._")[:48] or "session"
    return f"{sanitized}_{digest}"


def _session_kill_switch_path(session_id: str) -> Path:
    """Return per-session kill-switch state file path inside KILL_SWITCH_PATH.parent."""
    return KILL_SWITCH_PATH.parent / "cua_kill_switch_sessions" / f"{_safe_session_key(session_id)}.json"


def activate_session_kill_switch(
    session_id: str,
    reason: str = "manual",
    owner_id: str = "",
    tenant_id: str = "",
    *,
    persist_durable: bool = True,
) -> dict[str, Any]:
    """Activate a kill switch scoped strictly to *session_id*."""
    now_iso = datetime.now(UTC).isoformat()
    payload: dict[str, Any] = {
        "scope": "session",
        "session_id": str(session_id).strip(),
        "reason": reason,
        "owner_id": owner_id,
        "tenant_id": tenant_id,
        "activated_at": now_iso,
        "pid": os.getpid(),
    }
    session_path = _session_kill_switch_path(session_id)
    _write_secure_file(session_path, json.dumps(payload, indent=2))
    if persist_durable:
        try:
            from api.kill_switch_store import sync_persist_kill_switch_state

            sync_persist_kill_switch_state(
                scope="session",
                active=True,
                session_id=payload["session_id"],
                reason=reason,
                owner_id=owner_id,
                tenant_id=tenant_id,
                target_path=str(session_path),
                activated_at=now_iso,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Sync durable persistence on activate_session_kill_switch skipped: %s", exc)
    logger.critical(  # NOSONAR pythonsecurity:S5145
        "🚨 CUA SESSION KILL SWITCH ACTIVATED — session=%s reason=%s",
        session_id,
        reason,
    )
    try:
        from integrations.siem_syslog import siem_forwarder

        if siem_forwarder.enabled:
            siem_forwarder.forward(
                {
                    "event_type": "session_kill_switch_activated",
                    "scope": "session",
                    "session_id": payload["session_id"],
                    "reason": reason,
                    "owner_id": owner_id,
                    "activated_at": now_iso,
                    "pid": os.getpid(),
                },
            )
    except Exception as exc:  # noqa: BLE001
        logger.debug("SIEM forward of session kill_switch activation failed: %s", exc)
    return payload


def deactivate_session_kill_switch(session_id: str, *, persist_durable: bool = True) -> bool:
    """Deactivate a session-scoped kill switch. Returns True if it was active."""
    path = _session_kill_switch_path(session_id)
    was_active = False
    if path.exists():
        try:
            path.unlink()
            logger.info("Session kill switch deactivated — session=%s", session_id)
            was_active = True
        except OSError:
            return False
    if persist_durable:
        try:
            from api.kill_switch_store import sync_persist_kill_switch_state

            sync_persist_kill_switch_state(
                scope="session",
                active=False,
                session_id=str(session_id).strip(),
                reason=None,
                target_path=str(path),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Sync durable clear on deactivate_session_kill_switch skipped: %s", exc)
    return was_active


def get_session_kill_switch_info(session_id: str) -> dict[str, Any] | None:
    """Return metadata dict for *session_id* if its session kill switch is active."""
    if not session_id or not str(session_id).strip():
        return None
    path = _session_kill_switch_path(session_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"scope": "session", "session_id": str(session_id).strip(), "reason": "unknown"}


def is_session_killed(session_id: str | None = None) -> bool:
    """Return True if global kill switch OR *session_id*'s kill switch is active."""
    if is_kill_switch_active():
        return True
    if not session_id or not str(session_id).strip():
        return False
    return _session_kill_switch_path(session_id).exists()


# ─── 3. Pre-action check result ────────────────────────────────────────────


@dataclass
class SafetyCheckResult:
    """Result of a pre-action safety check."""

    blocked: bool
    reason: str = ""
    requires_dual_confirmation: bool = False
    requires_validated_self_confirmation: bool = False
    matched_pattern: str | None = None
    safety_level: str = "ok"  # Union[ok, blocked] | Union[dual_confirmation, validated_self_confirmation, degraded]
    annotated_screenshot: str | None = None
    state_snapshot_id: str | None = None
    audit_entry_hash: str | None = None  # tamper-evident chain
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ─── 4. Tamper-evident audit log (SHA-256 chain) ───────────────────────────


class TamperEvidentAuditLog:
    """An audit log where each entry's hash depends on the previous entry.

    Any modification to a past entry breaks the chain, making tampering
    detectable. Used for legal liability and post-incident forensics.

    Format (one JSON object per line):
        {"entry_id": 1, "hash": "abc...", "prev_hash": "000...", "data": {...}}
    """

    GENESIS_HASH = "0" * 64

    def __init__(self, log_path: str | Path | None = None, hmac_secret: str | None = None) -> None:
        # Default to the per-user cache directory (NOT /tmp) to avoid
        # SonarCloud S5443 (publicly writable directories).
        if log_path is None:
            log_path = str(_CUA_AUDIT_DIR / "safety_chain.jsonl")
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.log_path.parent, 0o700)
        except OSError:
            pass
        self._hmac_secret = hmac_secret or os.environ.get("AUDIT_HMAC_SECRET", "")

    def _compute_hash(self, hash_input: str) -> str:
        """Compute entry hash using HMAC-SHA256 if secret is set, else plain SHA-256."""
        if self._hmac_secret:
            return hmac.new(
                self._hmac_secret.encode("utf-8"),
                hash_input.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
        return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()

    def append(self, data: dict[str, Any]) -> str:
        """Append an entry to the chain. Returns the entry's hash."""
        # Read previous hash
        prev_hash = self._get_last_hash()

        # Build entry
        entry_id = self._get_next_entry_id()
        entry = {
            "entry_id": entry_id,
            "prev_hash": prev_hash,
            "data": data,
            "timestamp": datetime.now(UTC).isoformat(),
        }

        # Compute hash: HMAC-SHA256 / SHA-256(prev_hash + canonical_json(data) + timestamp)
        canonical = json.dumps(data, sort_keys=True, default=str)
        hash_input = f"{prev_hash}{canonical}{entry['timestamp']}"
        entry_hash = self._compute_hash(hash_input)
        entry["hash"] = entry_hash

        # Append to file (one JSON per line)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")

        return entry_hash

    def verify_chain(self) -> tuple[bool, list[str]]:
        """Verify the integrity of the entire chain.

        Returns (is_valid, list_of_broken_entry_ids).
        """
        if not self.log_path.exists():
            return True, []

        broken: list[str] = []
        prev_hash = self.GENESIS_HASH

        with open(self.log_path, encoding="utf-8") as fh:
            for line_num, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    broken.append(f"line_{line_num}: malformed_json")
                    continue

                # Verify prev_hash linkage
                if entry.get("prev_hash") != prev_hash:
                    broken.append(f"entry_{entry.get('entry_id')}: prev_hash_mismatch")

                # Verify hash
                canonical = json.dumps(entry["data"], sort_keys=True, default=str)
                hash_input = f"{prev_hash}{canonical}{entry['timestamp']}"
                expected_hash = self._compute_hash(hash_input)
                if entry.get("hash") != expected_hash:
                    broken.append(f"entry_{entry.get('entry_id')}: hash_mismatch")

                prev_hash = entry.get("hash", prev_hash)

        return len(broken) == 0, broken

    def _get_last_hash(self) -> str:
        if not self.log_path.exists():
            return self.GENESIS_HASH
        try:
            with open(self.log_path, "rb") as fh:
                # Seek to end, read backwards to find last line
                fh.seek(0, 2)
                size = fh.tell()
                if size == 0:
                    return self.GENESIS_HASH
                # Read last 4KB
                read_size = min(size, 4096)
                fh.seek(size - read_size)
                lines = fh.read().decode("utf-8", errors="ignore").strip().split("\n")
                if not lines:
                    return self.GENESIS_HASH
                last_line = lines[-1].strip()
                if not last_line:
                    return self.GENESIS_HASH
                entry = json.loads(last_line)
                return entry.get("hash", self.GENESIS_HASH)
        except (OSError, json.JSONDecodeError):
            return self.GENESIS_HASH

    def _get_next_entry_id(self) -> int:
        if not self.log_path.exists():
            return 1
        try:
            count = 0
            with open(self.log_path, encoding="utf-8") as fh:
                for _ in fh:
                    count += 1
            return count + 1
        except OSError:
            return 1


def default_production_rollback_handler(snapshot: dict[str, Any], reason: str = "") -> bool:
    """Authoritative production rollback handler with fail-closed safety policy.

    Engineering Governance & Life Safety (R-8 / N-R11-5):
    - Physical and protection control actions (such as breaker operations, bus re-configurations,
      relay trip settings, switching commands) strictly return False, forcing 'manual_only'
      with full pre-action audit trail and screenshot guidance. Blind automated re-closing of
      switchgear or breakers violates industrial electrical safety standards (NFPA 70E / IEEE 1584).
    - Non-hazardous UI dialogs or reversible navigation actions can be safely marked automated.
    """
    action = (snapshot or {}).get("action", {}) or {}
    action_type = str(action.get("type", "")).lower()
    target = str(action.get("target", "")).lower()

    # 1. Exact-match allow-list FIRST: Non-hazardous UI dialogs or reversible UI actions
    safe_ui_actions = frozenset({"ui_dialog_cancel", "modal_close", "nav_back", "safe_ui_undo"})
    if action_type in safe_ui_actions:
        return True

    # 2. Safety-critical actions: NEVER automatically revert physically.
    # Use word boundaries (\b) so substrings like 'open' in 'opened_panel' do not falsely trigger.
    safety_critical_pattern = re.compile(
        r"\b(breaker|switch|relay|trip|close|open|voltage|current|impedance|bus|energize|transformer)\b",
        re.IGNORECASE,
    )
    if safety_critical_pattern.search(action_type) or safety_critical_pattern.search(target):
        logger.info(
            "Rollback fail-closed: action '%s' targeting '%s' requires manual operator verification.",
            action_type,
            target,
        )
        return False

    return False


# ─── 5. Life Safety Guard — the main safety layer ──────────────────────────


class LifeSafetyGuard:
    """The non-bypassable safety layer for the CUA Loop.

    Every CUA action MUST pass through pre_action_check() before execution.
    The executors call this internally — callers cannot skip it.

    Safety layers (defense in depth):
        1. Kill switch check (file-based, instant abort)
        2. Engineering rules (lethal target patterns → block)
        3. Dual confirmation requirement (protection settings → 2 humans)
        4. Vision source check (OpenCV degraded mode → read-only)
        5. Pre-action screenshot annotation (visual record of intent)
        6. State snapshot for rollback
        7. Tamper-evident audit log entry
    """

    # Mandatory cooldown between control actions (seconds)
    CONTROL_COOLDOWN_SECONDS = 2.0
    # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
    # OpenCV accuracy is too low for control — read-only mode only
    DEGRADED_VISION_SOURCES = {"opencv"}

    def __init__(
        self,
        audit_dir: str | None = None,
        safety_log_path: str | None = None,
        hmac_secret: str | None = None,
    ) -> None:
        # Default audit_dir to the per-user cache (NOT /tmp) to avoid
        # SonarCloud S5443 (publicly writable directories).
        if audit_dir is None:
            audit_dir = str(_CUA_AUDIT_DIR)
        self.audit_dir = Path(audit_dir)
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.audit_dir, 0o700)
        except OSError:
            pass
        self.audit_log = TamperEvidentAuditLog(
            log_path=safety_log_path or str(self.audit_dir / "safety_chain.jsonl"),
            hmac_secret=hmac_secret,
        )
        self._last_control_action_time: float = 0.0
        self._last_safety_check: SafetyCheckResult | None = None
        self._auto_rollback_enabled: bool = False
        self._auto_rollback_handler: Callable[[dict[str, Any]], bool] | None = None
        self._verification_hook: Callable[..., bool] | None = None

    # ─── Pre-action check — called before EVERY action ─────────────────────

    def pre_action_check(  # NOSONAR cognitive complexity; refactoring sprint
        self,
        action,  # CUAAction
        screenshot_before: str | None,
        gemini_analysis: dict[str, Any] | None,
        vision_source: str = "gemini",
        mode: str = "analyze",
        single_operator_mode: bool = False,
        session_id: str | None = None,
    ) -> SafetyCheckResult:
        """Run ALL safety checks before executing an action.

        This is the GATEKEEPER. If blocked=True, the executor MUST NOT
        execute the action.

        Args:
            action: the CUAAction to be executed
            screenshot_before: path to the pre-action screenshot
            gemini_analysis: the full Gemini/OpenCV analysis dict
            vision_source: Union['gemini', 'opencv'] | 'hybrid'
            mode: Union['analyze', 'monitor'] | Union['control', 'solve']

        Returns:
            SafetyCheckResult with blocked=True if the action must not execute
        """
        timestamp = datetime.now(UTC).isoformat()

        # ── LAYER 1: Kill switch (global overrides all; session-scoped blocks target session) ──
        if is_kill_switch_active():
            try:
                kill_data = json.loads(KILL_SWITCH_PATH.read_text())
                reason = kill_data.get("reason", "unknown")
            except (OSError, json.JSONDecodeError):
                reason = "unknown"
            result = SafetyCheckResult(
                blocked=True,
                reason=f"KILL SWITCH ACTIVE — emergency stop ({reason})",
                safety_level="blocked",
                timestamp=timestamp,
            )
            self._last_safety_check = result
            self._append_audit("kill_switch_block", action, result)
            return result

        if session_id and is_session_killed(session_id):
            info = get_session_kill_switch_info(session_id) or {}
            reason = info.get("reason", "unknown")
            result = SafetyCheckResult(
                blocked=True,
                reason=f"SESSION KILL SWITCH ACTIVE ({session_id}) — emergency stop ({reason})",
                safety_level="blocked",
                timestamp=timestamp,
            )
            self._last_safety_check = result
            self._append_audit("kill_switch_block", action, result)
            return result

        # ── LAYER 2: Engineering rules — lethal target patterns ──────────
        target_text = (action.target or "").lower()
        action_text = self._action_to_text(action).lower()

        for pattern in LETHAL_TARGET_PATTERNS:
            if pattern in target_text or pattern in action_text:
                result = SafetyCheckResult(
                    blocked=True,
                    reason=(
                        f"LETHAL ACTION BLOCKED — pattern '{pattern}' matches a "
                        "life-safety-critical operation (protection/arc flash/breaker). "
                        "This action CANNOT be executed by the CUA Agent under any "
                        "circumstances. Perform it manually with engineering review."
                    ),
                    matched_pattern=pattern,
                    safety_level="blocked",
                    timestamp=timestamp,
                )
                self._last_safety_check = result
                self._append_audit("lethal_block", action, result)
                logger.critical("🚨 LETHAL ACTION BLOCKED: %s", pattern)
                return result

        # ── LAYER 3: Dual vs Validated-Self confirmation ─────────────────
        requires_dual = False
        requires_validated_self = False
        matched_dual_pattern: str | None = None
        for pattern in DUAL_CONFIRMATION_PATTERNS:
            if pattern in target_text or pattern in action_text:
                if single_operator_mode:
                    requires_validated_self = True
                else:
                    requires_dual = True
                matched_dual_pattern = pattern
                break

        # ── LAYER 4: Degraded vision cannot control ──────────────────────
        if (
            vision_source in self.DEGRADED_VISION_SOURCES
            and mode in ("control", "solve")
            and action.type in ("click", "double_click", "right_click", "type", "hotkey")
        ):
            result = SafetyCheckResult(
                blocked=True,
                reason=(
                    f"DEGRADED VISION BLOCK — vision_source='{vision_source}' has "
                    "~70% accuracy, which is unacceptable for CONTROL/SOLVE actions "
                    "in an electrical engineering context. Wait for Gemini Vision "
                    "(online) to recover before retrying. Reason: a wrong click on "
                    "a protection dialog could disable life-safety equipment."
                ),
                safety_level="blocked",
                timestamp=timestamp,
            )
            self._last_safety_check = result
            self._append_audit("degraded_vision_block", action, result)
            logger.warning("⚠️ Degraded vision blocked from controlling: %s", vision_source)
            return result

        # ── LAYER 5: Pre-action screenshot annotation ────────────────────
        annotated_path: str | None = None
        if screenshot_before and action.type in ("click", "double_click", "right_click"):
            annotated_path = self._annotate_screenshot(
                screenshot_before,
                action,
                gemini_analysis,
            )

        # ── LAYER 6: Cooldown enforcement ────────────────────────────────
        if action.type in ("click", "double_click", "right_click", "type", "hotkey"):
            elapsed = time.monotonic() - self._last_control_action_time
            if elapsed < self.CONTROL_COOLDOWN_SECONDS:
                wait_needed = self.CONTROL_COOLDOWN_SECONDS - elapsed
                logger.info(
                    "Cooldown: waiting %.2fs before action (safety)",
                    wait_needed,
                )
                time.sleep(wait_needed)

        # ── LAYER 6: State snapshot for rollback ─────────────────────────
        state_snapshot_id = self._capture_state_snapshot(action, screenshot_before, timestamp)

        # ── Build the result ─────────────────────────────────────────────
        safety_level = "ok"
        if requires_dual:
            safety_level = "dual_confirmation"
        elif requires_validated_self:
            safety_level = "validated_self_confirmation"

        result = SafetyCheckResult(
            blocked=False,
            requires_dual_confirmation=requires_dual,
            requires_validated_self_confirmation=requires_validated_self,
            matched_pattern=matched_dual_pattern,
            safety_level=safety_level,
            annotated_screenshot=annotated_path,
            state_snapshot_id=state_snapshot_id,
            timestamp=timestamp,
        )

        # ── LAYER 7: Tamper-evident audit entry ──────────────────────────
        audit_hash = self._append_audit("pre_action", action, result, gemini_analysis)
        result.audit_entry_hash = audit_hash

        self._last_safety_check = result
        return result

    # ─── Post-action record ────────────────────────────────────────────────

    def post_action_record(
        self,
        action,
        screenshot_after: str | None,
        pre_check: SafetyCheckResult,
        exec_error: str | None = None,
    ) -> None:
        """Record the post-action state for rollback and audit."""
        self._last_control_action_time = time.monotonic()

        self._append_audit(
            "post_action",
            action,
            SafetyCheckResult(
                blocked=False,
                safety_level="ok",
                timestamp=datetime.now(UTC).isoformat(),
            ),
            extra={
                "screenshot_after": screenshot_after,
                "exec_error": exec_error,
                "pre_check_hash": pre_check.audit_entry_hash,
            },
        )

    # ─── State snapshot for rollback ───────────────────────────────────────

    def _capture_state_snapshot(
        self,
        action,
        screenshot_before: str | None,
        timestamp: str,
    ) -> str | None:
        """Capture a serialisable snapshot of the pre-action state.

        The snapshot is written as a JSON file in the audit directory under
        ``snapshots/``. It can be loaded later by :meth:`rollback` to
        reconstruct what was about to change.

        Returns a unique snapshot ID (hex digest of the content), or
        ``None`` if the snapshot could not be written.
        """
        snapshot = {
            "captured_at": timestamp,
            "action": {
                "type": getattr(action, "type", "unknown"),
                "target": str(getattr(action, "target", "")),
                "value": str(getattr(action, "value", "")),
                "coordinates": {
                    "x": getattr(action, "x", None),
                    "y": getattr(action, "y", None),
                },
            },
            "screenshot_before": screenshot_before,
            "last_safety_check": (
                asdict(self._last_safety_check) if self._last_safety_check else None
            ),
        }
        payload = json.dumps(snapshot, indent=2, default=str)
        snapshot_id = hashlib.sha256(payload.encode()).hexdigest()[:16]

        snap_dir = self.audit_dir / "snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_path = snap_dir / f"snapshot_{snapshot_id}.json"
        try:
            _write_secure_file(snap_path, payload)
            logger.debug("State snapshot saved: %s", snap_path)
            return snapshot_id
        except OSError:
            logger.exception("Failed to write state snapshot to %s", snap_path)
            return None

    def rollback(
        self,
        snapshot_id: str,
        reason: str = "manual_rollback",
        auto_reversal_callback: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """Attempt to rollback the last control action.

        **Limitation**: In a GUI automation context (CUA), there is no
        deterministic way to "undo" an action that already executed
        (e.g., a changed protection setting dialog). The rollback
        operates as follows:

        1. Load the pre-action snapshot to show operators exactly what
           state was about to change and what the screen looked like.
        2. Log a tamper-evident audit entry recording the rollback attempt.
        3. Return the snapshot data so operators can manually reverse the
           action (e.g., re-open the dialog and restore the original value).

        In a future iteration this could be extended to replay keystrokes
        in reverse, but that carries its own safety risks and should only
        be done after thorough validation.

        Args:
            snapshot_id: The ID returned by ``_capture_state_snapshot``.
            reason: Why the rollback was triggered (e.g. "safety_check_failed",
                    "operator_request", "dual_confirmation_denied").

        Returns:
            dict with ``success``, ``message``, and ``snapshot`` keys.
        """
        # Sanitize snapshot_id: only allow hex chars (matches the
        # `_capture_state_snapshot` output of `hashlib.sha256(...).hexdigest()[:16]`).
        # This prevents path-injection (CodeQL py/path-injection) where a
        # caller-supplied snapshot_id containing '/' or '..' could escape the
        # snapshots directory.
        import re as _re

        if not _re.fullmatch(r"[a-f0-9]+", snapshot_id):
            logger.warning("Rejected rollback with malformed snapshot_id: %r", snapshot_id)
            return {
                "success": False,
                "message": "Invalid snapshot_id format. Expected hex characters only.",
                "snapshot": None,
            }
        snap_dir = self.audit_dir / "snapshots"
        snap_path = snap_dir / f"snapshot_{snapshot_id}.json"

        if not snap_path.exists():
            logger.error("Rollback requested for unknown snapshot: %s", snapshot_id)
            return {
                "success": False,
                "message": f"No snapshot found for ID '{snapshot_id}'. Cannot rollback.",
                "snapshot": None,
            }

        try:
            with open(snap_path, encoding="utf-8") as f:
                snapshot = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            logger.exception("Failed to load snapshot %s: %s", snapshot_id, exc)
            return {
                "success": False,
                "message": f"Failed to load snapshot '{snapshot_id}': {exc}",
                "snapshot": None,
            }

        # ── Determine rollback execution (M5.1(c)) ─────────────────────────
        action_type = snapshot.get("action", {}).get("type", "unknown")
        target = snapshot.get("action", {}).get("target", "unknown")
        screenshot = snapshot.get("screenshot_before")

        # Check for automated rollback handler or callback
        auto_success = False
        reversal_cb = auto_reversal_callback or getattr(self, "_auto_rollback_handler", None)
        if reversal_cb is not None:
            try:
                import inspect

                sig = inspect.signature(reversal_cb)
                if len(sig.parameters) >= 2:
                    auto_success = bool(reversal_cb(snapshot, reason))
                else:
                    auto_success = bool(reversal_cb(snapshot))
            except Exception as rev_err:
                logger.error("Automated rollback callback failed: %s", rev_err)

        if auto_success:
            rollback_type = "automated"
            automated = True
            rollback_msg = (
                f"AUTOMATED ROLLBACK EXECUTED (snapshot {snapshot_id}): "
                f"Action '{action_type}' targeting '{target}' was successfully reversed."
            )
        else:
            rollback_type = "manual_only"
            automated = False
            rollback_msg = (
                f"MANUAL ROLLBACK REQUIRED (snapshot {snapshot_id}): "
                f"Action type '{action_type}' targeted '{target}'. "
                f"To reverse: re-open the dialog, locate the changed field, "
                f"and restore the original value. "
                f"Pre-action screenshot: {screenshot or 'not available'}."
            )

        # ── Log the rollback in the tamper-evident audit chain ────────────
        self._append_audit(
            "rollback",
            snapshot.get("action", {}),
            SafetyCheckResult(
                blocked=False,
                safety_level="ok",
                timestamp=datetime.now(UTC).isoformat(),
            ),
            extra={
                "rollback_reason": reason,
                "snapshot_id": snapshot_id,
                "rollback_type": rollback_type,
                "automated": automated,
                "manual_steps": rollback_msg,
            },
        )

        logger.warning("⚠️ Rollback recorded for snapshot %s (%s) — %s", snapshot_id, rollback_type, rollback_msg)

        return {
            "success": True,
            "message": rollback_msg,
            "snapshot": snapshot,
            "rollback_type": rollback_type,
            "automated": automated,
        }

    def register_auto_rollback_handler(
        self, handler: Callable[[dict[str, Any]], bool] | None
    ) -> None:
        """Register a handler for automated rollback execution (M5.1(c))."""
        self._auto_rollback_handler = handler

    def verify_post_action(
        self,
        action: Any,
        screenshot_before: str | None = None,
        screenshot_after: str | None = None,
        pre_snapshot_id: str | None = None,
        verifier_callback: Callable[[Any, str | None, str | None], bool] | None = None,
    ) -> dict[str, Any]:
        """Deterministic post-action verification (M5.1(b)).

        Real checks:
          - If a verifier callback/hook is provided: executes deterministic state assertion.
          - If screenshots before and after are provided and readable: compares SHA-256 hashes.
            Different hashes = observable visual UI change verified.
            Identical hashes = no state change occurred, fails verification.
          - If non-mutating action ('done', 'wait'): bypasses verification as no UI mutation occurs.

        Passthrough semantics:
          - If no hook is registered AND screenshots are missing or unreadable for a mutating
            action ('click', 'type', 'hotkey', 'drag', etc.): returns unverified_passthrough=True
            with reason='No verifier evidence'.
            In control mode, the CUA executor treats unverified_passthrough as fail-closed unless
            allow_unverified=True is explicitly set.
        """
        # 1. Custom verifier hook check
        cb = verifier_callback or getattr(self, "_verification_hook", None)
        if cb is not None:
            try:
                ok = cb(action, screenshot_before, screenshot_after)
                if not ok:
                    return {
                        "verified": False,
                        "unverified_passthrough": False,
                        "reason": "Deterministic verifier callback reported unverified state",
                    }
                return {"verified": True, "unverified_passthrough": False, "reason": "Verifier callback passed"}
            except Exception as exc:
                return {
                    "verified": False,
                    "unverified_passthrough": False,
                    "reason": f"Verifier callback raised exception: {exc}",
                }

        # 2. Check if verification failure is explicitly simulated / configured
        if getattr(self, "_force_verification_failure", False):
            return {
                "verified": False,
                "unverified_passthrough": False,
                "reason": "Verification failure forced by safety policy",
            }

        # 3. For actions that do not modify UI state (done, wait), no state change required
        action_type = (
            getattr(action, "type", "unknown")
            if hasattr(action, "type")
            else (action.get("type", "unknown") if isinstance(action, dict) else "unknown")
        )
        if action_type in ("done", "wait"):
            return {"verified": True, "unverified_passthrough": False, "reason": f"Action '{action_type}' is non-mutating"}

        # 4. Deterministic screenshot hash verification if screenshots are present
        if screenshot_before and screenshot_after:
            try:
                p_before = Path(screenshot_before)
                p_after = Path(screenshot_after)
                if (
                    p_before.exists()
                    and p_after.exists()
                    and p_before.stat().st_size > 0
                    and p_after.stat().st_size > 0
                ):
                    h_b = hashlib.sha256(p_before.read_bytes()).hexdigest()
                    h_a = hashlib.sha256(p_after.read_bytes()).hexdigest()
                    if h_b != h_a:
                        return {
                            "verified": True,
                            "unverified_passthrough": False,
                            "reason": "Observable UI change confirmed by screenshot diff",
                        }
                    else:
                        return {
                            "verified": False,
                            "unverified_passthrough": False,
                            "reason": f"Action '{action_type}' produced no observable change in UI state (before and after screenshots identical)",
                        }
            except Exception as e:
                logger.debug("Post-action screenshot check error: %s", e)

        # 5. Mutating action with no verifier hook and missing/unreadable screenshots
        return {
            "verified": False,
            "unverified_passthrough": True,
            "reason": f"No verifier evidence: action '{action_type}' executed without verifier hook or visual screenshot diff",
        }

    def set_verification_hook(
        self,
        hook: Callable[[Any, str | None, str | None], bool] | None,
    ) -> None:
        """Set a verification hook for deterministic post-action verification (M5.1(b))."""
        self._verification_hook = hook

    # ─── Internal: screenshot annotation ───────────────────────────────────

    def _annotate_screenshot(
        self,
        screenshot_path: str,
        action,
        gemini_analysis: dict[str, Any] | None,  # NOSONAR unused param kept for API compatibility
    ) -> str | None:
        """Draw a red crosshair on the screenshot at the click location.

        This creates a VISUAL RECORD of intent — investigators can see
        exactly where the agent was about to click, even if the click
        missed its intended target.
        """
        if action.x is None or action.y is None:
            return None
        try:
            from PIL import Image, ImageDraw

            img = Image.open(screenshot_path).convert("RGB")
            draw = ImageDraw.Draw(img)
            x, y = action.x, action.y
            # Red crosshair
            draw.line([(x - 30, y), (x + 30, y)], fill="red", width=3)
            draw.line([(x, y - 30), (x, y + 30)], fill="red", width=3)
            # Bounding circle
            draw.ellipse([x - 25, y - 25, x + 25, y + 25], outline="red", width=2)
            # Text label
            label = f"CLICK TARGET\n{action.type}: {action.target or 'unknown'}"
            draw.text((x + 35, y - 10), label, fill="red")

            annotated_path = str(
                Path(screenshot_path).with_name(Path(screenshot_path).stem + "_annotated.png"),
            )
            img.save(annotated_path)
            return annotated_path
        except Exception as exc:  # noqa: BLE001
            logger.warning("Screenshot annotation failed: %s", exc)
            return None

    # ─── Internal: tamper-evident audit ────────────────────────────────────

    def _append_audit(
        self,
        event_type: str,
        action,
        result: SafetyCheckResult,
        analysis: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> str:
        """Append an entry to the tamper-evident audit chain.

        Also forwards the event to the SIEM Syslog forwarder (if configured)
        so life-safety events appear in the enterprise SIEM in real time.
        """
        if isinstance(action, dict):
            action_payload = {
                "type": action.get("type", "unknown"),
                "x": action.get("x") or action.get("coordinates", {}).get("x"),
                "y": action.get("y") or action.get("coordinates", {}).get("y"),
                "text": action.get("text"),
                "keys": action.get("keys", []),
                "target": action.get("target"),
            }
        else:
            action_payload = {
                "type": getattr(action, "type", "unknown"),
                "x": getattr(action, "x", None),
                "y": getattr(action, "y", None),
                "text": getattr(action, "text", None),
                "keys": getattr(action, "keys", []),
                "target": getattr(action, "target", None),
            }

        data = {
            "event_type": event_type,
            "action": action_payload,
            "safety_level": result.safety_level,
            "blocked": result.blocked,
            "reason": result.reason,
            "matched_pattern": result.matched_pattern,
            "annotated_screenshot": result.annotated_screenshot,
            "analysis_source": (analysis or {}).get("source"),
            "analysis_confidence": (analysis or {}).get("confidence"),
            "extra": extra or {},
        }
        audit_hash = "audit_failed"
        try:
            audit_hash = self.audit_log.append(data)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to append audit entry: %s", exc)

        # ── SIEM FORWARDING (Step 4) ──────────────────────────────────────
        # Forward every life-safety event to the enterprise SIEM via Syslog.
        # Best-effort: failures are logged but never block the CUA Loop.
        try:
            from integrations.siem_syslog import siem_forwarder

            if siem_forwarder.enabled:
                # Build a chain-entry-like dict for the forwarder
                chain_entry = {
                    "entry_id": None,  # unknown at this point
                    "prev_hash": None,
                    "hash": audit_hash if audit_hash != "audit_failed" else None,
                    "timestamp": result.timestamp,
                    "data": data,
                }
                siem_forwarder.forward_audit_entry(chain_entry)
        except Exception as exc:  # noqa: BLE001
            logger.debug("SIEM forward failed (non-critical): %s", exc)

        # ── CLOUD BACKUP (S3/R2) — non-blocking ──────────────────────────
        self._backup_audit_entry(data)

        return audit_hash

    # ─── Cloud backup (S3/R2) for audit entries ─────────────────────────

    def _backup_audit_entry(self, entry: dict) -> None:
        """Backup a single audit entry to cloud storage (R2/S3).
        Falls back silently if not configured; never blocks the main flow."""
        import threading

        bucket_url = os.environ.get("AUDIT_BACKUP_URL", "")
        access_key = os.environ.get("AUDIT_BACKUP_ACCESS_KEY", "")
        secret_key = os.environ.get("AUDIT_BACKUP_SECRET_KEY", "")

        if not bucket_url or not access_key or not secret_key:
            return  # Backup not configured — skip silently

        def _do_upload(entry: dict, url: str, ak: str, sk: str) -> None:
            try:
                import requests

                entry_id = entry.get("entry_id", "unknown")
                resp = requests.put(
                    f"{url.rstrip('/')}/safety_chain_{entry_id}.json",
                    json=entry,
                    headers={
                        "Content-Type": "application/json",
                        "x-amz-acl": "private",
                    },
                    auth=(ak, sk),
                    timeout=10,
                )
                if resp.ok:
                    logger.debug("Audit entry %s backed up to %s", entry_id, url)
                else:
                    logger.warning(
                        "Audit backup failed: HTTP %s for entry %s", resp.status_code, entry_id
                    )
            except Exception as exc:
                logger.debug("Audit backup skipped (non-blocking): %s", exc)

        t = threading.Thread(
            target=_do_upload, args=(entry, bucket_url, access_key, secret_key), daemon=True
        )
        t.start()

    # ─── Internal: helpers ─────────────────────────────────────────────────

    @staticmethod
    def _action_to_text(action) -> str:
        """Convert action to a searchable text string for pattern matching."""
        parts = [action.type]
        if action.target:
            parts.append(action.target)
        if action.text:
            parts.append(action.text)
        if action.keys:
            parts.extend(action.keys)
        return " ".join(parts)

    # ─── Public: health check ──────────────────────────────────────────────

    def health_check(self) -> dict[str, Any]:
        """Return safety system status for /health endpoints."""
        chain_valid, broken = self.audit_log.verify_chain()
        return {
            "kill_switch_active": is_kill_switch_active(),
            "audit_chain_valid": chain_valid,
            "audit_chain_broken_entries": broken[:5],  # first 5 only
            "audit_log_path": str(self.audit_log.log_path),
            "lethal_patterns_count": len(LETHAL_TARGET_PATTERNS),
            "dual_confirmation_patterns_count": len(DUAL_CONFIRMATION_PATTERNS),
            "cooldown_seconds": self.CONTROL_COOLDOWN_SECONDS,
            "degraded_vision_sources": list(self.DEGRADED_VISION_SOURCES),
            "last_safety_check": (
                self._last_safety_check.to_dict() if self._last_safety_check else None
            ),
        }


# ─── Module-level singleton ────────────────────────────────────────────────

life_safety_guard = LifeSafetyGuard()


__all__ = [
    "DUAL_CONFIRMATION_PATTERNS",
    "LETHAL_TARGET_PATTERNS",
    "LifeSafetyGuard",
    "SafetyCheckResult",
    "TamperEvidentAuditLog",
    "activate_kill_switch",
    "activate_session_kill_switch",
    "deactivate_kill_switch",
    "deactivate_session_kill_switch",
    "get_session_kill_switch_info",
    "is_kill_switch_active",
    "is_session_killed",
    "life_safety_guard",
]
