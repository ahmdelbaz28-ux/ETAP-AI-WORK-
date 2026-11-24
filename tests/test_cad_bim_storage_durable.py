"""tests/test_cad_bim_storage_durable.py — Verification of Phase B Durable Storage.

Proves:
1. Artifact bytes survive container rebuilds on Hugging Face Spaces (B-1, B-3).
2. Simulates an empty local directory (rebuild) and confirms bytes are recovered
   with 100% byte equality from the durable database BLOB source of truth.
3. Path traversal guard remains strictly enforced (B-4).
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
import pytest
from httpx import ASGITransport, AsyncClient

from api.routes import app
from cad_bim.storage_service import CadStorageService


@pytest.mark.asyncio
async def test_rebuild_survival_and_byte_equality():
    """B-3: Prove an artifact survives a simulated container rebuild (empty temp dir)."""
    # 1. Initialize storage with an isolated local cache folder
    temp_dir_1 = Path(tempfile.mkdtemp(prefix="cad_cache_run1_"))
    service = CadStorageService(base_local_dir=temp_dir_1)

    tenant_id = "tenant_rebuild_test"
    study_id = "study_survival_001"
    filename = "drawing_rebuild_test.dxf"
    # Authentic test payload
    original_data = b"SECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n" * 200  # ~6 KB

    try:
        # 2. Save artifact (persists to durable DB BLOB + populates local cache 1)
        file_key, url = await service.save_artifact(
            tenant_id=tenant_id,
            study_run_id=study_id,
            filename=filename,
            data=original_data,
            content_type="application/dxf",
        )
        assert file_key.endswith("drawing_rebuild_test.dxf")

        # Verify it was cached in temp_dir_1
        cached_file_1 = temp_dir_1 / file_key.replace("/", "\\")
        assert cached_file_1.exists()

        # 3. SIMULATE CONTAINER REBUILD / RESTART
        # Wipe temp_dir_1 completely! All local files are vanished.
        shutil.rmtree(temp_dir_1, ignore_errors=True)
        assert not temp_dir_1.exists()

        # 4. Create new service instance with a fresh, empty temp folder (new container disk)
        temp_dir_2 = Path(tempfile.mkdtemp(prefix="cad_cache_run2_"))
        restarted_service = CadStorageService(base_local_dir=temp_dir_2)

        # 5. Fetch artifact bytes from restarted service
        recovered_data = await restarted_service.get_artifact_bytes(file_key)

        # 6. ASSERT 100% BYTE EQUALITY
        assert recovered_data is not None
        assert len(recovered_data) == len(original_data)
        assert recovered_data == original_data

        # 7. Verify local cache was re-hydrated
        cached_file_2 = temp_dir_2 / file_key.replace("/", "\\")
        assert cached_file_2.exists()
        assert cached_file_2.read_bytes() == original_data

    finally:
        shutil.rmtree(temp_dir_1, ignore_errors=True)
        shutil.rmtree(temp_dir_2, ignore_errors=True)


@pytest.mark.asyncio
async def test_api_download_resolves_through_durable_storage():
    """B-4: Verify GET /artifacts/file/{file_path} resolves through DB when local disk is wiped."""
    from cad_bim.storage_service import storage_service

    tenant_id = "tenant_api_durable"
    study_id = "study_api_002"
    filename = "api_survival_drawing.dxf"
    original_data = b"DXF_DATA_PERSISTENT_BLOB_TEST_123456789"

    # Save artifact
    file_key, _ = await storage_service.save_artifact(
        tenant_id=tenant_id,
        study_run_id=study_id,
        filename=filename,
        data=original_data,
        content_type="application/dxf",
    )

    # Delete local cached file to simulate container wipe
    local_cached_file = storage_service.local_dir / file_key.replace("/", "\\")
    if local_cached_file.exists():
        local_cached_file.unlink()
    assert not local_cached_file.exists()

    # Call endpoint GET /api/v1/cad-bim/artifacts/file/{file_key}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(f"/api/v1/cad-bim/artifacts/file/{file_key}")
        assert resp.status_code == 200
        assert resp.content == original_data
        assert resp.headers["content-type"] == "application/dxf"

        # Verify path traversal rejection (either 400 from handler or 403 from RASP defense-in-depth)
        bad_resp = await client.get("/api/v1/cad-bim/artifacts/file/../../../etc/passwd")
        assert bad_resp.status_code in (400, 403)


@pytest.mark.asyncio
async def test_artifact_size_cap_413_rejection():
    """Gate A: Verify artifact size cap rejection with HTTP 413 when exceeding 10MB."""
    from fastapi import HTTPException
    service = CadStorageService(max_bytes=1024 * 1024)  # 1 MB test cap

    oversized_data = b"X" * (1024 * 1024 + 100)  # Exceeds cap

    with pytest.raises(HTTPException) as exc_info:
        await service.save_artifact(
            tenant_id="tenant_cap_test",
            study_run_id="study_oversized_01",
            filename="oversized.dxf",
            data=oversized_data,
        )

    assert exc_info.value.status_code == 413
    assert exc_info.value.detail["code"] == "ARTIFACT_TOO_LARGE"
    assert "exceeds maximum allowed limit" in exc_info.value.detail["message"]
    assert "يتجاوز الحد الأقصى" in exc_info.value.detail["message"]


@pytest.mark.asyncio
async def test_artifact_30_day_retention_purge():
    """Gate A: Verify 30-day retention job purges expired BLOBs and preserves fresh ones."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import text
    from api.database import async_session

    service = CadStorageService()
    tenant_id = "tenant_retention_test"

    # 1. Create a fresh artifact (should survive)
    fresh_key, _ = await service.save_artifact(
        tenant_id=tenant_id,
        study_run_id="study_fresh_01",
        filename="fresh_drawing.dxf",
        data=b"FRESH_DATA_BLOB_SURVIVES",
    )

    # 2. Create an expired artifact (older than 30 days)
    expired_key, _ = await service.save_artifact(
        tenant_id=tenant_id,
        study_run_id="study_expired_01",
        filename="expired_drawing.dxf",
        data=b"EXPIRED_DATA_BLOB_PURGED",
    )

    # Manually backdate the expired artifact created_at timestamp to 35 days ago
    backdate = datetime.now(timezone.utc) - timedelta(days=35)
    async with async_session() as session:
        await session.execute(
            text("UPDATE cad_bim_artifacts SET created_at = :backdate WHERE file_key = :file_key"),
            {"backdate": backdate, "file_key": expired_key},
        )
        await session.commit()

    # 3. Run retention purge job for 30 days
    purged_count = await service.purge_expired_artifacts(days=30)
    assert purged_count >= 1

    # 4. Verify fresh artifact survives with bytes intact
    fresh_bytes = await service.get_artifact_bytes(fresh_key)
    assert fresh_bytes == b"FRESH_DATA_BLOB_SURVIVES"

    # 5. Verify expired artifact BLOB was purged from database
    async with async_session() as session:
        res = await session.execute(
            text("SELECT file_data FROM cad_bim_artifacts WHERE file_key = :file_key"),
            {"file_key": expired_key},
        )
        row = res.fetchone()
        assert row is not None
        assert row[0] is None  # file_data BLOB purged to reclaim DB storage!
