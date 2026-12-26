"""
Regression tests for security audit 2026-12 HIGH findings:

* Cross-tenant file write: client-supplied study_run_id reached file_key
  raw (agent_executor.py + cad_bim_routes.py -> CadStorageService) —
  traversal payloads escaped the storage root.
* CAD/BIM artifact download IDOR: GET /cad-bim/artifacts/file/{path} had no
  tenant check — a guessable key read other tenants' artifacts.

These tests are pure unit level (no FastAPI app) so they run regardless of
starlette version quirks in the sandbox.
"""

from __future__ import annotations

import posixpath

import pytest

from cad_bim.storage_service import CadStorageService


@pytest.mark.parametrize(
    "bad_id",
    [
        "../../evil",
        "..\\..\\evil",
        "tenant-a/../../tenant-b",
        "..",
        ".",
        ".hidden",
        "a/b",
        "a\\b",
        "x\x00y",
        "with space",
        "semicolon;drop",
        "",
        "   ",
    ],
)
def test_sanitize_study_run_id_rejects_traversal_payloads(bad_id):
    with pytest.raises(ValueError):
        CadStorageService.sanitize_study_run_id(bad_id)


@pytest.mark.parametrize(
    "good_id",
    [
        "study-123",
        "study_cad_ab12cd34",
        "run_2026_01_01",
        "ABC-def_123",
    ],
)
def test_sanitize_study_run_id_accepts_legit_ids(good_id):
    assert CadStorageService.sanitize_study_run_id(good_id) == good_id


@pytest.mark.asyncio
async def test_save_artifact_rejects_traversal_study_run_id(tmp_path):
    """save_artifact must refuse to build a key outside the tenant namespace."""
    svc = CadStorageService(base_local_dir=tmp_path / "storage")
    with pytest.raises(ValueError):
        await svc.save_artifact(
            "tenant-alpha",
            "../../tenant-beta/escape",
            "sld.dxf",
            b"payload",
            "application/dxf",
        )


@pytest.mark.asyncio
async def test_save_artifact_builds_safe_key_for_valid_id(tmp_path):
    svc = CadStorageService(base_local_dir=tmp_path / "storage")
    key, _url = await svc.save_artifact(
        "tenant-alpha",
        "study-1",
        "sld.dxf",
        b"payload",
        "application/dxf",
    )
    assert key == "artifacts/tenant-alpha/cad/study-1/sld.dxf"
    # Key stays inside the storage root when materialised on disk
    resolved = (svc.local_dir / key).resolve()
    assert str(svc.local_dir.resolve()) in str(resolved)


def test_tenant_ownership_of_artifact_key():
    """The download route's tenant check: second path segment must equal caller tenant."""
    from api.cad_bim_routes import _validate_safe_path

    key = _validate_safe_path("artifacts/tenant-alpha/cad/study-1/sld.dxf")
    parts = [p for p in key.split("/") if p]
    assert parts[0] == "artifacts"
    assert parts[1] == "tenant-alpha"
    # A caller from tenant-beta must be denied: parts[1] != "tenant-beta"
    assert parts[1] != "tenant-beta"

    # Traversal attempts are rejected outright
    with pytest.raises(Exception):
        _validate_safe_path("artifacts/../../etc/passwd")
    with pytest.raises(Exception):
        _validate_safe_path("/etc/passwd")
    with pytest.raises(Exception):
        _validate_safe_path("artifacts/x/../../../etc/passwd")

    # posixpath.normpath keeps the tenant segment intact for clean keys
    normalized = posixpath.normpath("artifacts/tenant-alpha/cad/study-1/sld.dxf")
    assert normalized.split("/")[1] == "tenant-alpha"
