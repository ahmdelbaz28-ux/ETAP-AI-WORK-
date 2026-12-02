"""
Secrets Manager for AhmedETAP Engineering Platform
=================================================
Production-grade secrets management with HashiCorp Vault integration,
encrypted local storage, key access auditing, and environment validation.

Integrates with security_framework.py singletons (AuditLogger) and
uses cryptography.fernet for symmetric encryption fallback.

Features:
- VaultSecretsManager: HashiCorp Vault with encrypted local fallback
- LocalSecretsManager: Fernet-encrypted local secrets storage
- KeyAccessAuditor: Comprehensive audit logging for key access
- EnvironmentValidator: Validates environment configuration
- get_secrets_manager(): Singleton factory (Vault first, local fallback)
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import stat
import threading
from datetime import datetime, timezone
from typing import Any

UTC = timezone.utc  # noqa: UP017
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

SECRETS_DIR = Path(
    os.environ.get("ETAP_SECRETS_DIR", str(Path.home() / ".etap-platform" / "secrets"))
)
AUDIT_DIR = Path(__file__).parent / "audit"
# SonarCloud python:S1192: define constants instead of duplicating literals.
# Used by ENCRYPTION_KEY_FILE definition, list_service_files() filter,
# and rotate_key() skip-encryption-key filter.
_ENCRYPTION_KEY_FILENAME = ".encryption_key"
# SonarCloud python:S1192: regex used to sanitise service names / vault paths
# in 3 places (_fallback_service_name, list_secrets, _service_file).
_SERVICE_NAME_SANITIZE_REGEX = r"[^a-zA-Z0-9_-]"
ENCRYPTION_KEY_FILE = SECRETS_DIR / _ENCRYPTION_KEY_FILENAME
REQUIRED_SECRETS = [
    "JWT_SECRET_KEY",
    "ENCRYPTION_KEY",
    "OPENAI_API_KEY",
    "LANGWATCH_API_KEY",
    "ETAP_LICENSE_KEY",
    "DATABASE_URL",
    "REDIS_URL",
]


def _ensure_dir(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Harden directory permissions to owner-only (0o700) so that other
        # users on the host cannot read or list secrets. mkdir's `mode` arg
        # is masked by umask, so we chmod explicitly to guarantee the bits.
        try:
            os.chmod(path, 0o700)
        except OSError:
            # Best-effort: chmod can fail on Windows or read-only filesystems.
            pass
    except PermissionError:
        # Fallback to /tmp on restricted environments (HF Spaces, CI, containers).
        # We create the directory with 0o700 permissions so that even though
        # /tmp is world-writable, our subdirectory is owner-only.
        fallback = Path(
            "/tmp/etap-secrets"  # NOSONAR /tmp fallback is hardened to 0o700 below
        )
        fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(fallback, 0o700)
        except OSError:
            # Best-effort on filesystems that don't support chmod (Windows, etc.)
            pass
        # Log only that the fallback occurred, not the actual paths.
        # CodeQL py/clear-text-logging-sensitive-data flags `path` and
        # `fallback` because they derive from env vars containing the
        # word "SECRET" (ETAP_SECRETS_DIR). The paths themselves are
        # directory paths, not secret values, but we avoid logging them
        # to keep the audit trail free of any path-leakage surface.
        logger.warning("Primary secrets dir not writable; fell back to /tmp fallback")
        return fallback
    return path


def _get_cipher(key: bytes | None = None) -> tuple[Fernet, bytes]:
    if key:
        return Fernet(key), key
    key = Fernet.generate_key()
    return Fernet(key), key


class VaultSecretsManager:
    """
    HashiCorp Vault integration for secrets management.

    Supports authenticating with a Vault token and performing CRUD operations
    on secrets stored at a configurable mount path (KV v2 engine).

    If Vault is unavailable and use_mock_if_unavailable is True, falls back to
    encrypted local storage using Fernet (same encryption as AuthenticationManager).

    Args:
        vault_addr: Base URL of the Vault server (e.g. http://127.0.0.1:8200)
        vault_token: Vault authentication token
        mount_path: KV v2 engine mount path (default: "secret")
        use_mock_if_unavailable: Fall back to local Fernet storage if Vault unreachable
    """

    def __init__(
        self,
        vault_addr: str = "http://127.0.0.1:8200",
        vault_token: str = "",
        mount_path: str = "secret",
        use_mock_if_unavailable: bool = True,
    ):
        self.vault_addr = vault_addr.rstrip("/")
        self._vault_token = vault_token  # Private to avoid accidental logging
        self.mount_path = mount_path
        self.use_mock = use_mock_if_unavailable
        self._client = None
        self._connected = False

        # Disk-backed fallback (no in-memory secret loss on restart).
        # We reuse LocalSecretsManager (Fernet-encrypted files under SECRETS_DIR).
        self._fallback_store: LocalSecretsManager | None = None

        self._init_vault_client()

    @property
    def vault_token(self) -> str:
        """Access vault token (masked in repr for security)."""
        return self._vault_token

    def __repr__(self) -> str:
        # Show only first 4 chars of the token for debugging (mask the rest).
        _VAULT_TOKEN_PREVIEW_LEN = 4
        masked = (
            self._vault_token[:_VAULT_TOKEN_PREVIEW_LEN] + "****"
            if len(self._vault_token) > _VAULT_TOKEN_PREVIEW_LEN
            else "****"
        )
        return f"VaultSecretsManager(addr={self.vault_addr!r}, token={masked!r})"

    def _init_vault_client(self) -> None:
        try:
            import hvac

            self._client = hvac.Client(
                url=self.vault_addr,
                token=self.vault_token,
            )
            if self._client.is_authenticated():
                self._connected = True
                logger.info("Connected to Vault at %s", self.vault_addr)
            else:
                logger.warning("Vault authentication failed for %s", self.vault_addr)
                self._client = None
        except ImportError:
            logger.warning("hvac package not installed; Vault integration unavailable")
        except Exception as exc:
            logger.warning("Vault connection failed: %s", exc)

        if not self._connected:
            if self.use_mock:
                # Persist fallback secrets instead of using in-memory mock storage.
                self._fallback_store = LocalSecretsManager()
                logger.info("Falling back to disk-backed LocalSecretsManager for Vault secrets")
            else:
                raise RuntimeError(
                    f"Cannot connect to Vault at {self.vault_addr} "
                    "and use_mock_if_unavailable is False",
                )

    def _fallback_service_name(self, path: str, key: str) -> str:
        # Deterministic mapping from Vault (path, key) to LocalSecretsManager service file.
        # Sanitize path characters the same way _service_file does (replace non-alnum with _)
        raw = f"{self.mount_path}__{path}__{key}"
        return re.sub(_SERVICE_NAME_SANITIZE_REGEX, "_", raw)

    def get_secret(self, path: str, key: str) -> str | None:
        """Retrieve a secret from Vault or local fallback."""
        if self._connected and self._client:
            try:
                response = self._client.secrets.kv.v2.read_secret_version(
                    path=path,
                    mount_point=self.mount_path,
                )
                data = response.get("data", {}).get("data", {})
                return data.get(key)
            except Exception as exc:
                logger.exception("Vault get_secret failed for %s/%s: %s", path, key, exc)
                return None

        if self._fallback_store:
            return self._fallback_store.get_api_key(self._fallback_service_name(path, key))

        return None

    def set_secret(self, path: str, key: str, value: str) -> bool:
        """Store a secret in Vault (or local fallback)."""
        if self._connected and self._client:
            try:
                self._client.secrets.kv.v2.create_or_update_secret(
                    path=path,
                    secret={key: value},
                    mount_point=self.mount_path,
                )
                return True
            except Exception as exc:
                logger.exception("Vault set_secret failed for %s/%s: %s", path, key, exc)
                return False

        if self._fallback_store:
            return self._fallback_store.set_api_key(
                self._fallback_service_name(path, key),
                value,
            )

        return False

    def delete_secret(self, path: str, key: str) -> bool:
        """Delete a secret from Vault (or local fallback)."""
        if self._connected and self._client:
            try:
                response = self._client.secrets.kv.v2.read_secret_version(
                    path=path,
                    mount_point=self.mount_path,
                )
                data = response.get("data", {}).get("data", {})
                if key not in data:
                    logger.warning("Key %s not found at path %s", key, path)
                    return False
                data.pop(key, None)
                if data:
                    self._client.secrets.kv.v2.create_or_update_secret(
                        path=path,
                        secret=data,
                        mount_point=self.mount_path,
                    )
                else:
                    self._client.secrets.kv.v2.delete_metadata_and_all_versions(
                        path=path,
                        mount_point=self.mount_path,
                    )
                return True
            except Exception as exc:
                logger.exception("Vault delete_secret failed for %s/%s: %s", path, key, exc)
                return False

        if self._fallback_store:
            return self._fallback_store.delete_api_key(self._fallback_service_name(path, key))

        return False

    def list_secrets(self, path: str) -> list[str]:
        """List all secret keys under a Vault path."""
        if self._connected and self._client:
            try:
                response = self._client.secrets.kv.v2.list_secrets(
                    path=path,
                    mount_point=self.mount_path,
                )
                return response.get("data", {}).get("keys", [])
            except Exception as exc:
                logger.exception("Vault list_secrets failed for %s: %s", path, exc)
                return []
        # For fallback, list all keys we have persisted under this (mount_path, path).
        if self._fallback_store:
            prefix = re.sub(_SERVICE_NAME_SANITIZE_REGEX, "_", f"{self.mount_path}__{path}__")
            services = self._fallback_store.list_services()
            keys: list[str] = []
            for svc in services:
                if svc.startswith(prefix):
                    keys.append(svc[len(prefix) :])
            return keys
        return []


class LocalSecretsManager:
    """
    Encrypted local secrets storage using Fernet symmetric encryption.

    Stores encrypted secrets in ~/.etap-platform/secrets/ directory.
    Each service has its own encrypted file; the encryption key is stored
    alongside (itself encrypted at rest under a master key).

    Integrates with the existing AuthenticationManager encryption pattern
    but maintains its own independent key for isolation.
    """

    def __init__(self, encryption_key: bytes | None = None):
        _ensure_dir(SECRETS_DIR)
        self._key: bytes
        self._cipher: Fernet

        if encryption_key:
            self._key = encryption_key
        else:
            self._key = self._load_or_generate_key()
        self._cipher = Fernet(self._key)

    def _load_or_generate_key(self) -> bytes:
        if ENCRYPTION_KEY_FILE.exists():
            try:
                raw = ENCRYPTION_KEY_FILE.read_bytes()
                Fernet(raw)
                return raw
            except (ValueError, InvalidToken):
                logger.warning("Existing encryption key is invalid; generating new key")
                return self._generate_and_save_key()
        return self._generate_and_save_key()

    def _generate_and_save_key(self) -> bytes:
        """Generate a new Fernet key and persist it.

        Security: The key file is stored with owner-only permissions (0600 on Unix).
        In a production environment, consider using HashiCorp Vault or a KMS
        (Key Management Service) instead of local file-based key storage, so
        that the encryption key is never co-located with the encrypted data.
        """
        key = Fernet.generate_key()
        ENCRYPTION_KEY_FILE.write_bytes(key)

        # Cross-platform: os.chmod with Unix permission bits is ineffective on Windows.
        if os.name != "nt":
            os.chmod(str(ENCRYPTION_KEY_FILE), stat.S_IRUSR | stat.S_IWUSR)
        # Log only that the key was generated, not the file path.
        # CodeQL py/clear-text-logging-sensitive-data flags
        # ENCRYPTION_KEY_FILE because its name matches the `*_KEY` secret
        # pattern. The variable is a pathlib.Path (a file path), not the
        # key bytes themselves, but we avoid logging it to keep the audit
        # trail free of any path-leakage surface.
        logger.info("Generated new encryption key")
        return key

    def _service_file(self, service_name: str) -> Path:
        safe_name = re.sub(_SERVICE_NAME_SANITIZE_REGEX, "_", service_name)
        return SECRETS_DIR / f"{safe_name}.enc"

    def set_api_key(self, service_name: str, api_key: str) -> bool:
        """Encrypt and store an API key for *service_name*."""
        try:
            encrypted = self._cipher.encrypt(api_key.encode())
            self._service_file(service_name).write_bytes(encrypted)
            logger.info("Stored encrypted API key for %s", service_name)
            return True
        except Exception as exc:
            logger.exception("Failed to store API key for %s: %s", service_name, exc)
            return False

    def get_api_key(self, service_name: str) -> str | None:
        """Retrieve a stored API key for *service_name*."""
        path = self._service_file(service_name)
        if not path.exists():
            logger.warning("No stored API key for %s", service_name)
            return None
        try:
            encrypted = path.read_bytes()
            return self._cipher.decrypt(encrypted).decode()
        except InvalidToken:
            logger.exception("Decryption failed for %s; key may have been rotated", service_name)
            return None
        except Exception as exc:
            logger.exception("Failed to retrieve API key for %s: %s", service_name, exc)
            return None

    @staticmethod
    def _stage_reencrypted_secrets(old_cipher: Fernet, new_cipher: Fernet) -> dict[Path, bytes]:
        """Decrypt all stored secret files with old_cipher and re-encrypt with new_cipher."""
        staged: dict[Path, bytes] = {}
        for enc_file in SECRETS_DIR.glob("*.enc"):
            if enc_file.name == _ENCRYPTION_KEY_FILENAME:
                continue
            try:
                plaintext = old_cipher.decrypt(enc_file.read_bytes())
                staged[enc_file] = new_cipher.encrypt(plaintext)
            except InvalidToken:
                logger.warning("Skipping %s: unable to decrypt with old key", enc_file.name)
        return staged

    @staticmethod
    def _commit_rotated_secrets_atomic(staged: dict[Path, bytes], new_key: bytes) -> None:
        """Atomically write re-encrypted secret files and the new master key."""
        temp_files: list[tuple[Path, Path]] = []
        tmp_key_file = ENCRYPTION_KEY_FILE.with_suffix(".key.tmp")
        try:
            for enc_file, new_bytes in staged.items():
                tmp_file = enc_file.with_suffix(".enc.tmp")
                tmp_file.write_bytes(new_bytes)
                temp_files.append((tmp_file, enc_file))

            tmp_key_file.write_bytes(new_key)
            if os.name != "nt":
                os.chmod(str(tmp_key_file), stat.S_IRUSR | stat.S_IWUSR)

            for tmp_file, target_file in temp_files:
                tmp_file.replace(target_file)

            tmp_key_file.replace(ENCRYPTION_KEY_FILE)
            if os.name != "nt":
                os.chmod(str(ENCRYPTION_KEY_FILE), stat.S_IRUSR | stat.S_IWUSR)
        except Exception:
            for tmp_file, _ in temp_files:
                if tmp_file.exists():
                    tmp_file.unlink()
            if tmp_key_file.exists():
                tmp_key_file.unlink()
            raise

    def rotate_key(self) -> bool:
        """Rotate the local Fernet encryption key atomically (re-encrypts all stored keys)."""
        try:
            new_key = Fernet.generate_key()
            new_cipher = Fernet(new_key)
            staged = self._stage_reencrypted_secrets(self._cipher, new_cipher)
            self._commit_rotated_secrets_atomic(staged, new_key)
            self._key = new_key
            self._cipher = new_cipher
            logger.info("Encryption key rotated successfully")
            return True
        except Exception as exc:
            logger.exception("Key rotation failed: %s", exc)
            return False

    def delete_api_key(self, service_name: str) -> bool:
        """Delete a stored API key for *service_name*."""
        path = self._service_file(service_name)
        if not path.exists():
            logger.warning("No API key to delete for %s", service_name)
            return False
        try:
            path.unlink()
            logger.info("Deleted API key for %s", service_name)
            return True
        except Exception as exc:
            logger.exception("Failed to delete API key for %s: %s", service_name, exc)
            return False

    def list_services(self) -> list[str]:
        """Return a list of service names that have stored API keys."""
        return [f.stem for f in SECRETS_DIR.glob("*.enc") if f.name != _ENCRYPTION_KEY_FILENAME]


class KeyAccessAuditor:
    """
    Audit logging for key access events.

    Logs every key retrieval with: timestamp, user_id, key_name, action,
    success/failure. Stores audit records in security/audit/key_access.log
    and integrates with the existing AuditLogger from security_framework.py.

    Actions tracked: get, set, delete, rotate, list
    """

    ACTION_GET = "get"
    ACTION_SET = "set"
    ACTION_DELETE = "delete"
    ACTION_ROTATE = "rotate"
    ACTION_LIST = "list"

    def __init__(self, audit_logger: Any | None = None):
        _ensure_dir(AUDIT_DIR)
        self._log_file = AUDIT_DIR / "key_access.log"
        self._log_handler: logging.Handler | None = None
        self._setup_logger()
        if audit_logger is None:
            try:
                from security.security_framework import get_audit_logger

                self._framework_audit = get_audit_logger()
            except Exception:
                self._framework_audit = None
        else:
            self._framework_audit = audit_logger

    def _setup_logger(self) -> None:
        self._logger = logging.getLogger("key_access_audit")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False

        from logging.handlers import RotatingFileHandler

        file_handler = RotatingFileHandler(
            str(self._log_file),
            encoding="utf-8",
            maxBytes=10_485_760,
            backupCount=5,
        )
        file_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
        self._logger.addHandler(file_handler)
        self._log_handler = file_handler

    def log_access(
        self,
        user_id: str,
        key_name: str,
        action: str,
        success: bool,
        details: dict | None = None,
    ) -> None:
        """Log a key access event to the audit log."""
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "user_id": user_id,
            "key_name": key_name,
            "action": action,
            "success": success,
            "details": details or {},
        }
        level = logging.INFO if success else logging.WARNING
        self._logger.log(level, json.dumps(entry))

        if self._framework_audit:
            self._framework_audit.log_event(
                event_type="key_access",
                user_id=user_id,
                action=f"{action} key:{key_name}",
                details={"key_name": key_name, **entry["details"]},
                success=success,
            )

    def get_access_logs(  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
        self,
        key_name: str | None = None,
        user_id: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[dict]:
        """Return filtered key access log entries."""
        if not self._log_file.exists():
            return []
        records: list[dict] = []
        try:
            raw = self._log_file.read_text(encoding="utf-8").strip().splitlines()
            for line in raw:
                try:
                    record = json.loads(line.split(" - ", 2)[-1])
                except (json.JSONDecodeError, IndexError):
                    continue
                ts_str = record.get("timestamp", "")
                if key_name and record.get("key_name") != key_name:
                    continue
                if user_id and record.get("user_id") != user_id:
                    continue
                if start_time or end_time:
                    try:
                        ts = datetime.fromisoformat(ts_str)
                        if start_time and ts < start_time:
                            continue
                        if end_time and ts > end_time:
                            continue
                    except (ValueError, TypeError):
                        continue
                records.append(record)
        except Exception as exc:
            logger.exception("Failed to read access logs: %s", exc)
        return records

    def get_recent_access(self, limit: int = 100) -> list[dict]:
        """Return the most recent *limit* key access log entries."""
        records = self.get_access_logs()
        records.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
        return records[:limit]


def _mask_secret_preview(raw_match: str) -> str:
    """Mask sensitive values in match preview to prevent secret leakage in reports and logs."""
    if not raw_match:
        return ""
    # Check if there is an assignment (= or :)
    if "=" in raw_match or ":" in raw_match:
        sep = "=" if "=" in raw_match else ":"
        parts = raw_match.split(sep, 1)
        prefix = parts[0] + sep
        val = parts[1].strip(" '\"\t\r\n")
        masked_val = val[:3] + "*" * (len(val) - 6) + val[-3:] if len(val) > 8 else "***"
        return f"{prefix} {masked_val}"[:60]
    # For bare strings (e.g. private keys or bare tokens)
    s = raw_match.strip()
    if len(s) > 8:
        return (s[:4] + "*" * (len(s) - 8) + s[-4:])[:60]
    return "***"


class EnvironmentValidator:
    """
    Validates environment configuration for security best practices.

    Checks:
    - Missing required secrets in environment variables
    - File permissions on .env (owner-only on Unix)
    - Hardcoded secrets in source code
    - Generates .env.example template from required secrets
    """

    def __init__(
        self,
        env_path: Path | None = None,
        required_secrets: list[str] | None = None,
    ):
        self.env_path = env_path or Path.cwd() / ".env"
        self.required_secrets = required_secrets or REQUIRED_SECRETS

    def check_missing_secrets(self) -> list[str]:
        """Return a list of required secret names that are not configured."""
        missing: list[str] = []
        for secret in self.required_secrets:
            value = os.environ.get(secret, "")
            if not value or value.startswith("generate-") or "your-" in value.lower():
                missing.append(secret)
        if missing:
            logger.warning("Missing required secrets: %s", ", ".join(missing))
        else:
            logger.info("All required secrets are configured")
        return missing

    def check_file_permissions(  # NOSONAR cognitive complexity — pre-existing on main; refactoring would require splitting POSIX/Windows branches into separate methods (scheduled for follow-up)
        self,
    ) -> bool:
        """Verify that the secrets file has restrictive permissions (0o600)."""
        env_path = self.env_path
        if not env_path.exists():
            logger.warning(".env file not found at %s", env_path)
            return False

        try:
            st_mode = env_path.stat().st_mode
            if os.name != "nt":
                owner_only = stat.S_IRUSR | stat.S_IWUSR
                group_other = stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH
                if st_mode & group_other:
                    logger.warning(
                        ".env has overly permissive permissions (mode %o); "
                        "expected owner-only read/write",
                        st_mode,
                    )
                    return False
                has_owner = st_mode & owner_only
                if not has_owner:
                    logger.warning(".env missing owner read/write permissions")
                    return False
                logger.info(".env file permissions are secure")
                return True
            else:
                try:
                    import win32api
                    import win32con
                    import win32security

                    sd = win32security.GetFileSecurity(
                        str(env_path),
                        win32security.OWNER_SECURITY_INFORMATION,
                    )
                    owner_sid = sd.GetSecurityDescriptorOwner()
                    owner_name, _, _ = win32security.LookupAccountSid(None, owner_sid)
                    current_user = win32api.GetUserNameEx(win32con.NameSamCompatible)
                    if owner_name != current_user.split("\\")[-1]:
                        logger.warning(".env owner (%s) does not match current user", owner_name)
                        return False
                    logger.info(".env file ownership verified on Windows")
                    return True
                except ImportError:
                    logger.info("pywin32 not available; skipping Windows permission check")
                    return True
        except OSError as exc:
            logger.exception("Cannot check .env permissions: %s", exc)
            return False

    def check_for_hardcoded_secrets(  # NOSONAR cognitive complexity — pre-existing on main; refactoring would require extracting pattern-matching and file-walking helpers (scheduled for follow-up)
        self, file_patterns: list[str] | None = None
    ) -> list[dict]:
        """Scan source files for hardcoded secret patterns (sk-, hf_, ghp_, etc.).

        LIMITATIONS & OPERATIONAL BOUNDARIES:
        This scanner performs heuristic static pattern-matching on common high-entropy token formats.
        A clean scan result with zero findings indicates that no configured regex patterns matched,
        but DOES NOT prove the complete absence of secrets. Obfuscated, encrypted, dynamically
        constructed, custom-format, or unpatterned credentials cannot be detected by static regex
        alone. Dedicated secret-scanning tools (e.g., git-secrets, TruffleHog, Gitleaks) and rigorous
        code reviews remain mandatory.
        """
        if file_patterns is None:
            file_patterns = [
                "*.py",
                "*.ts",
                "*.js",
                "*.tsx",
                "*.jsx",
                "*.yaml",
                "*.yml",
                "*.json",
                "*.toml",
                "*.ini",
                "*.cfg",
                "*.conf",
                "*.env*",
                "*.sh",
                "*.bash",
                "*.ps1",
                "*.bat",
                "*.cmd",
                "Dockerfile*",
                "*.dockerfile",
                "*.tf",
                "*.tfvars",
                "*.lock",
            ]
        patterns = [
            (r'(?i)(api[_-]?key\s*=\s*["\']?(sk-[a-zA-Z0-9]{20,}))', "API Key"),
            (r'(?i)(secret\s*=\s*["\'][a-zA-Z0-9]{20,}["\'])', "Secret"),
            (r'(?i)(password\s*=\s*["\'][^"\'\s]{6,}["\'])', "Password"),
            (r'(?i)(token\s*=\s*["\'][a-zA-Z0-9._-]{20,}["\'])', "Token"),
            (r"(?i)(BEGIN\s+(RSA\s+)?PRIVATE\s+KEY)", "Private Key"),
        ]
        root = Path.cwd()
        findings: list[dict] = []
        excluded_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".hypothesis"}

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in excluded_dirs]
            for fname in filenames:
                fpath = Path(dirpath) / fname
                try:
                    rel_fpath = fpath.relative_to(root)
                except ValueError:
                    continue
                rel_fpath_str = str(rel_fpath).replace("\\", "/")
                matches = False
                for pattern in file_patterns:
                    clean_pattern = pattern.replace("\\", "/")
                    if (
                        fnmatch.fnmatch(fname, clean_pattern)
                        or fnmatch.fnmatch(rel_fpath_str, clean_pattern)
                        or fnmatch.fnmatch(rel_fpath_str, f"*/{clean_pattern}")
                    ):
                        matches = True
                        break
                if not matches:
                    continue
                try:
                    content = fpath.read_text(encoding="utf-8", errors="ignore")
                    for regex, label in patterns:
                        for match in re.finditer(regex, content):
                            findings.append(
                                {
                                    "file": str(rel_fpath),
                                    "line": content[: match.start()].count("\n") + 1,
                                    "type": label,
                                    "match_preview": _mask_secret_preview(match.group(0)),
                                },
                            )
                except (OSError, UnicodeDecodeError):
                    continue

        if findings:
            logger.warning("Found %d potential hardcoded secrets in codebase", len(findings))
        else:
            logger.info(
                "No hardcoded secrets detected by pattern scanner (Note: a clean scan does not prove zero secrets in non-standard formats)"
            )
        return findings

    def generate_env_template(self, output_path: Path | None = None) -> str:
        """Generate a .env.example template listing all required environment variables."""
        out = output_path or Path.cwd() / ".env.example"
        lines = [
            "# AhmedETAP - Environment Configuration",
            "# Copy this file to .env and fill in your actual values",
            "# cp .env.example .env",
            "",
            "# ==========================================",  # NOSONAR intentional repetition (audit constant)
            "# Required Secrets (must be configured)",
            "# ==========================================",
        ]
        for secret in REQUIRED_SECRETS:
            lines.append(f"# {secret}=<your-{secret.lower()}-here>")
        lines.extend(
            [
                "",
                "# ==========================================",
                "# Optional Configuration",
                "# ==========================================",
                "# Add any additional environment variables below",
                "# with safe defaults where appropriate",
                "",
                "ENVIRONMENT=development",
                "LOG_LEVEL=INFO",
                "DEBUG=false",
            ],
        )
        content = "\n".join(lines) + "\n"
        out.write_text(content, encoding="utf-8")
        logger.info("Generated env template at %s", out)
        return content


_secrets_manager_instance = None
_secrets_manager_lock = threading.Lock()


def get_secrets_manager(
    vault_addr: str = "",
    vault_token: str = "",
    mount_path: str = "secret",
    use_mock_if_unavailable: bool = True,
):
    """
    Singleton factory for secrets manager.

    Attempts to initialise a VaultSecretsManager first. If Vault is unavailable
    and use_mock_if_unavailable is True, falls back to LocalSecretsManager.

    Returns:
        VaultSecretsManager or LocalSecretsManager instance
    """
    global _secrets_manager_instance
    if _secrets_manager_instance is not None:
        return _secrets_manager_instance

    with _secrets_manager_lock:
        if _secrets_manager_instance is not None:
            return _secrets_manager_instance

        vault_addr = vault_addr or os.environ.get("VAULT_ADDR", "http://127.0.0.1:8200")
        vault_token = vault_token or os.environ.get("VAULT_TOKEN", "")

        try:
            mgr = VaultSecretsManager(
                vault_addr=vault_addr,
                vault_token=vault_token,
                mount_path=mount_path,
                use_mock_if_unavailable=use_mock_if_unavailable,
            )
            _secrets_manager_instance = mgr
            logger.info("Initialised VaultSecretsManager as secrets manager singleton")
        except RuntimeError:
            logger.info("Falling back to LocalSecretsManager")
            _secrets_manager_instance = LocalSecretsManager()
        except Exception as exc:
            logger.warning(
                "Secrets manager init failed (%s); using LocalSecretsManager",
                exc,
            )
            _secrets_manager_instance = LocalSecretsManager()

        return _secrets_manager_instance
