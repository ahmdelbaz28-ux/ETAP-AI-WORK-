"""cad_bim/storage_service.py — Resilient durable storage service for CAD & BIM artifacts.

Provides seamless storage integration with Cloudflare R2 when enabled,
and automatic fallback to persistent database BLOB storage (BYTEA on PostgreSQL)
as the authoritative source of truth.
Local disk storage acts strictly as an ephemeral cache (supporting Hugging Face Spaces
container rebuild survival without data loss).
"""

from __future__ import annotations

import logging
import os
import posixpath
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Cache directory for artifacts on local filesystem
LOCAL_STORAGE_DIR = Path(__file__).resolve().parent.parent / "data" / "cad_bim_storage"

# Default maximum artifact size (10 MB per Gate A / Mitigation F-P15-4)
DEFAULT_MAX_ARTIFACT_BYTES = 10 * 1024 * 1024


class CadStorageService:
    """Manages storage of DXF drawings, PNG previews, and BIM assets."""

    def __init__(self, base_local_dir: Optional[Path] = None, max_bytes: Optional[int] = None):
        self.local_dir = base_local_dir or LOCAL_STORAGE_DIR
        self.local_dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes or int(os.getenv("MAX_CAD_ARTIFACT_BYTES", str(DEFAULT_MAX_ARTIFACT_BYTES)))
        self.is_spaces_mode = bool(os.getenv("SPACE_ID") or os.getenv("IS_SPACES") or os.getenv("ENVIRONMENT") == "production")
        if self.is_spaces_mode:
            logger.info("CadStorageService operating in Cloud/Spaces mode: Local disk is ephemeral cache; DB BLOB / R2 is durable source of truth.")

    @staticmethod
    def sanitize_study_run_id(study_run_id: str) -> str:
        """Sanitise a client-supplied study_run_id before it joins a file key.

        SECURITY (audit 2026-12 HIGH — cross-tenant file write): the raw id
        used to be concatenated into ``artifacts/{tenant}/cad/{id}/{name}``;
        traversal payloads (``../../..``) escaped the storage root. Allowed
        characters are alphanumerics, dash, underscore and dot; leading dots,
        path separators and empty results are rejected with ValueError.
        """
        raw = str(study_run_id or "").strip()
        if not raw:
            raise ValueError("study_run_id cannot be empty")
        if len(raw) > 128:
            raise ValueError("study_run_id exceeds 128 characters")
        if raw in (".", "..") or raw.startswith("."):
            raise ValueError("study_run_id must not start with a dot")
        if "/" in raw or "\\" in raw or ".." in raw or "\x00" in raw:
            raise ValueError("study_run_id must not contain path separators or traversal sequences")
        if not all(c.isalnum() or c in "-_" for c in raw):
            raise ValueError("study_run_id may only contain alphanumerics, dash and underscore")
        return raw

    def _get_r2_instance(self):
        """Safely import and retrieve configured R2 storage module."""
        try:
            import api.r2_storage as r2_mod

            if getattr(r2_mod, "R2_ENABLED", False):
                return r2_mod
        except Exception as e:
            logger.debug("R2 storage not available: %s", e)
        return None

    async def save_artifact(
        self,
        tenant_id: str,
        study_run_id: str,
        filename: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        db_session: Optional[Any] = None,
    ) -> tuple[str, str]:
        """Save artifact bytes either to Cloudflare R2 or durable DB blob + local cache.

        Returns:
            tuple[file_key, access_or_presigned_url]
        """
        clean_name = posixpath.basename(filename)
        # SECURITY (audit 2026-12 HIGH): study_run_id is client-supplied and
        # used to reach the file key unvalidated — traversal write outside
        # the storage root. Sanitise at this single chokepoint.
        clean_study_run_id = self.sanitize_study_run_id(study_run_id)
        file_key = f"artifacts/{tenant_id}/cad/{clean_study_run_id}/{clean_name}"

        # Gate A: Enforce artifact size cap before any R2 or DB BLOB write
        if len(data) > self.max_bytes:
            msg = (
                f"Artifact size {len(data)} bytes exceeds maximum allowed limit of {self.max_bytes} bytes (10MB). "
                f"/ حجم الملف {len(data)} بايت يتجاوز الحد الأقصى المسموح به {self.max_bytes} بايت (10 ميجابايت)."
            )
            logger.warning("Artifact upload rejected (HTTP 413): %s", msg)
            from fastapi import HTTPException, status
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={"code": "ARTIFACT_TOO_LARGE", "message": msg},
            )

        # 1. Attempt Cloudflare R2 if configured
        r2_inst = self._get_r2_instance()
        if r2_inst is not None:
            try:
                await r2_inst.upload(file_key, data, content_type)
                presigned_url = r2_inst.presign(file_key, expires=86400)  # 24 hours
                logger.info("Artifact saved to Cloudflare R2: %s", file_key)
                # Also cache locally
                self._cache_locally(file_key, data)
                return file_key, presigned_url
            except Exception as e:
                logger.warning("R2 upload failed (%s); falling back to durable DB blob storage.", e)

        # 2. Durable Database BLOB Storage (Authoritative source of truth on HF Spaces)
        await self._persist_blob_to_db(
            file_key=file_key,
            tenant_id=tenant_id,
            study_run_id=study_run_id,
            artifact_type="dxf" if clean_name.endswith(".dxf") else ("preview_png" if clean_name.endswith(".png") else "blob"),
            data=data,
            db_session=db_session,
        )

        # 3. Local disk cache
        local_target = self._cache_locally(file_key, data)
        local_url = f"/api/v1/cad-bim/artifacts/file/{file_key}"
        logger.info("Artifact saved to durable DB + local cache: %s (%d bytes)", local_target, len(data))
        return file_key, local_url

    def _cache_locally(self, file_key: str, data: bytes) -> Path:
        """Cache artifact bytes to local disk directory."""
        local_target = self.local_dir / file_key.replace("/", os.sep)
        local_target.parent.mkdir(parents=True, exist_ok=True)
        local_target.write_bytes(data)
        return local_target

    async def _persist_blob_to_db(
        self,
        file_key: str,
        tenant_id: str,
        study_run_id: str,
        artifact_type: str,
        data: bytes,
        db_session: Optional[Any] = None,
    ) -> None:
        """Write or update artifact BLOB bytes into cad_bim_artifacts table."""
        from sqlalchemy import text

        async def _do_persist(session):
            # Check if record exists
            check_q = text("SELECT id FROM cad_bim_artifacts WHERE file_key = :file_key")
            existing = (await session.execute(check_q, {"file_key": file_key})).fetchone()

            if existing:
                upd_q = text("""
                    UPDATE cad_bim_artifacts
                    SET file_data = :file_data, file_size = :file_size
                    WHERE file_key = :file_key
                """)
                await session.execute(upd_q, {"file_data": data, "file_size": len(data), "file_key": file_key})
            else:
                import uuid
                ins_q = text("""
                    INSERT INTO cad_bim_artifacts (
                        id, tenant_id, study_run_id, artifact_type, file_key,
                        file_size, file_data, metadata_json, created_at
                    ) VALUES (
                        :id, :tenant_id, :study_run_id, :artifact_type, :file_key,
                        :file_size, :file_data, '{}', CURRENT_TIMESTAMP
                    )
                """)
                await session.execute(
                    ins_q,
                    {
                        "id": str(uuid.uuid4()),
                        "tenant_id": tenant_id,
                        "study_run_id": study_run_id,
                        "artifact_type": artifact_type,
                        "file_key": file_key,
                        "file_size": len(data),
                        "file_data": data,
                    },
                )
            await session.commit()

        if db_session is not None:
            try:
                await _do_persist(db_session)
                return
            except Exception as e:
                logger.warning("Provided db_session persist failed: %s; trying fallback session.", e)

        try:
            from api.database import async_session
            async with async_session() as session:
                await _do_persist(session)
        except Exception as exc:
            logger.warning("DB BLOB persistence failed (%s); local cache only.", exc)

    async def get_artifact_bytes(self, file_key: str) -> Optional[bytes]:
        """Retrieve artifact bytes from local cache, Cloudflare R2, or durable DB blob."""
        # 1. Check local cache (Fast path)
        local_target = self.local_dir / file_key.replace("/", os.sep)
        if local_target.exists():
            return local_target.read_bytes()

        # 2. Check R2 if configured
        r2_inst = self._get_r2_instance()
        if r2_inst is not None:
            try:
                data = await r2_inst.download(file_key)
                if data is not None:
                    self._cache_locally(file_key, data)
                    return data
            except Exception as e:
                logger.debug("R2 download error for %s: %s", file_key, e)

        # 3. Check durable Database BLOB (Survives container rebuilds on Hugging Face Spaces)
        try:
            from sqlalchemy import text

            from api.database import async_session
            async with async_session() as session:
                res = await session.execute(
                    text("SELECT file_data FROM cad_bim_artifacts WHERE file_key = :file_key AND file_data IS NOT NULL"),
                    {"file_key": file_key},
                )
                row = res.fetchone()
                if row and row[0]:
                    data = bytes(row[0])
                    # Re-populate local cache for subsequent fast reads
                    self._cache_locally(file_key, data)
                    logger.info("Restored artifact %s from durable DB BLOB into local cache (%d bytes)", file_key, len(data))
                    return data
        except Exception as db_err:
            logger.warning("Error fetching artifact BLOB from DB for %s: %s", file_key, db_err)

        return None

    async def purge_expired_artifacts(self, days: int = 30, db_session: Optional[Any] = None) -> int:
        """Purge artifact BLOBs older than specified days (default 30) per Masterplan v1.1 §3 (Gate A).

        Clears file_data BLOB from database and deletes local cache files to reclaim storage,
        preserving metadata rows with purged indicator.
        Returns the count of purged artifacts.
        """
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import text
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)

        async def _do_purge(session) -> int:
            sel_q = text("SELECT file_key FROM cad_bim_artifacts WHERE created_at < :cutoff AND file_data IS NOT NULL")
            rows = (await session.execute(sel_q, {"cutoff": cutoff})).fetchall()
            r2_inst = self._get_r2_instance()
            r2_deleted = 0
            r2_failed = 0
            for r in rows:
                k = r[0]
                local_f = self.local_dir / k.replace("/", os.sep)
                if local_f.exists():
                    try:
                        local_f.unlink()
                    except Exception as err:
                        logger.debug("Could not unlink cache file %s: %s", local_f, err)

                # Gate C / Gate F.4: Purge object from Cloudflare R2 if configured (fail-closed visibility)
                if r2_inst is not None:
                    try:
                        await r2_inst.delete(k)
                        r2_deleted += 1
                    except Exception as r2_err:
                        r2_failed += 1
                        logger.warning(
                            "R2 object deletion failed for expired artifact key '%s': %s",
                            k,
                            r2_err,
                        )

            upd_q = text("""
                UPDATE cad_bim_artifacts
                SET file_data = NULL
                WHERE created_at < :cutoff AND file_data IS NOT NULL
            """)
            await session.execute(upd_q, {"cutoff": cutoff})
            await session.commit()
            count = len(rows)
            logger.info(
                "Purged %d expired CAD/BIM artifact BLOBs older than %d days (cutoff: %s, r2_deleted=%d, r2_failed=%d)",
                count,
                days,
                cutoff.isoformat(),
                r2_deleted,
                r2_failed,
            )
            if r2_failed > 0:
                logger.warning(
                    "R2 purge summary: r2_deleted=%d, r2_failed=%d (orphan reconciliation required)",
                    r2_deleted,
                    r2_failed,
                )
            return count

        if db_session is not None:
            return await _do_purge(db_session)

        try:
            from api.database import async_session
            async with async_session() as session:
                return await _do_purge(session)
        except Exception as exc:
            logger.error("Failed to execute purge_expired_artifacts: %s", exc)
            return 0

    def get_presigned_or_local_url(self, file_key: str, expires: int = 86400) -> str:
        """Get presigned URL from R2 or local route URL."""
        r2_inst = self._get_r2_instance()
        if r2_inst is not None:
            try:
                return r2_inst.presign(file_key, expires=expires)
            except Exception:
                pass
        return f"/api/v1/cad-bim/artifacts/file/{file_key}"


# Global singleton instance
storage_service = CadStorageService()
