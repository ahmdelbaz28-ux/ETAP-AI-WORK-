"""cad_bim/storage_service.py — Resilient storage service for CAD & BIM artifacts.

Provides seamless storage integration with Cloudflare R2 when enabled,
and automatic fallback to local durable storage during development, testing,
or when R2 is in standby.
"""

from __future__ import annotations

import logging
import os
import posixpath
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Fallback local directory for artifacts
LOCAL_STORAGE_DIR = Path(__file__).resolve().parent.parent / "data" / "cad_bim_storage"


class CadStorageService:
    """Manages storage of DXF drawings, PNG previews, and BIM assets."""

    def __init__(self, base_local_dir: Optional[Path] = None):
        self.local_dir = base_local_dir or LOCAL_STORAGE_DIR
        self.local_dir.mkdir(parents=True, exist_ok=True)

    def _get_r2_instance(self):
        """Safely import and retrieve configured R2 instance."""
        try:
            from api.r2_storage import R2_ENABLED, r2
            if R2_ENABLED:
                return r2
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
    ) -> tuple[str, str]:
        """Save artifact bytes either to Cloudflare R2 or local disk fallback.

        Returns:
            tuple[file_key, access_or_presigned_url]
        """
        clean_name = posixpath.basename(filename)
        file_key = f"artifacts/{tenant_id}/cad/{study_run_id}/{clean_name}"

        # 1. Attempt Cloudflare R2 if configured
        r2_inst = self._get_r2_instance()
        if r2_inst is not None:
            try:
                await r2_inst.upload(file_key, data, content_type)
                presigned_url = r2_inst.presign(file_key, expires=86400)  # 24 hours
                logger.info("Artifact saved to Cloudflare R2: %s", file_key)
                return file_key, presigned_url
            except Exception as e:
                logger.warning("R2 upload failed (%s); falling back to local storage.", e)

        # 2. Resilient local disk fallback
        local_target = self.local_dir / file_key.replace("/", os.sep)
        local_target.parent.mkdir(parents=True, exist_ok=True)
        local_target.write_bytes(data)

        local_url = f"/api/v1/cad-bim/artifacts/file/{file_key}"
        logger.info("Artifact saved to local storage: %s (%d bytes)", local_target, len(data))
        return file_key, local_url

    async def get_artifact_bytes(self, file_key: str) -> Optional[bytes]:
        """Retrieve artifact bytes from R2 or local disk."""
        r2_inst = self._get_r2_instance()
        if r2_inst is not None:
            try:
                data = await r2_inst.download(file_key)
                if data is not None:
                    return data
            except Exception as e:
                logger.debug("R2 download error for %s: %s", file_key, e)

        # Check local fallback
        local_target = self.local_dir / file_key.replace("/", os.sep)
        if local_target.exists():
            return local_target.read_bytes()

        return None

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
