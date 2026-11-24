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
