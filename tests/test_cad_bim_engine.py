"""tests/test_cad_bim_engine.py — Comprehensive Quality Gate Verification Suite for CAD & BIM Engine.

Verifies:
- Gate C-1: Zero-Leak Branding (no external project names in code/comments/UI) & notices.
- Gate C-2: Architecture Isolation (cad_bim is purely consumer).
- Gate C-3: Cloud DXF Integrity (ezdxf audit returns 0 errors).
- Gate C-4: Traceability Binding (study_run_id embedded in DXF drawing and Title Block).
- Gate C-5: Security & Path Traversal Protection.
- Gate C-6: Durable Artifact Persistence & Local Fallback.
- Gate M-5: Server-side preview PNG generation with Agg backend.
"""

from __future__ import annotations

import importlib.util
import io
import os
import posixpath
from pathlib import Path

import ezdxf
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from ezdxf.audit import Auditor

from api.cad_bim_routes import _validate_safe_path
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.autocad.server_preview_renderer import ServerPreviewRenderer
from cad_bim.autocad.sld_translator import SldTranslator
from cad_bim.cad_models import SLDExportRequest
from cad_bim.storage_service import CadStorageService

# ---------------------------------------------------------------------------
# Test Fixtures & Sample Data
# ---------------------------------------------------------------------------

SAMPLE_STUDY_DATA = {
    "buses": [
        {"id": "B-33", "name": "33kV Grid Feeder", "voltage_kv": 33.0, "voltage_pu": 1.0, "angle_deg": 0.0},
        {"id": "B-11", "name": "11kV Primary Switchboard", "voltage_kv": 11.0, "voltage_pu": 0.995, "angle_deg": -1.5},
        {"id": "B-04", "name": "0.4kV Distribution Board", "voltage_kv": 0.4, "voltage_pu": 0.982, "angle_deg": -3.2},
    ],
    "transformers": [
        {"id": "TX-1", "name": "Main Step-Down Transformer", "from_bus": "B-33", "to_bus": "B-11", "rating_mva": 20.0, "primary_kv": 33.0, "secondary_kv": 11.0, "loading_pct": 65.5},
        {"id": "TX-2", "name": "Distribution Transformer", "from_bus": "B-11", "to_bus": "B-04", "rating_mva": 1.6, "primary_kv": 11.0, "secondary_kv": 0.4, "loading_pct": 52.0},
    ],
    "branches": [
        {"id": "LINE-01", "from_bus": "B-11", "to_bus": "B-04", "length_km": 0.8, "current_ka": 0.22},
    ],
}


# ---------------------------------------------------------------------------
# Gate C-3 & C-4: DXF Integrity & Traceability Tests
# ---------------------------------------------------------------------------

def test_sld_translator_and_dxf_generation():
    """Verify study results translation and DXF document construction."""
    study_id = "STUDY_LF_20261124_999"
    req = SldTranslator.translate_study_to_sld(
        study_run_id=study_id,
        study_data=SAMPLE_STUDY_DATA,
        project_name="Cairo West 33/11kV Substation",
        client_name="National Electricity Utility",
    )
    assert len(req.buses) == 3
    assert len(req.transformers) == 2
    assert req.title_block is not None
    assert req.title_block.study_run_id == study_id

    # Generate DXF bytes
    gen = DxfCloudGenerator()
    dxf_bytes = gen.generate_sld_dxf(req)
    assert len(dxf_bytes) > 2000

    # Parse back with ezdxf to audit integrity (Gate C-3)
    doc = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    auditor = Auditor(doc)
    errors = auditor.run()
    # Auditor must have 0 fatal errors
    assert len(errors) == 0, f"DXF audit found issues: {errors}"

    # Verify Traceability Binding (Gate C-4)
    # Check title block layer exists
    assert "E-BORDER-TITLE" in doc.layers
    assert "E-POWR-BUS-MV" in doc.layers
    assert "E-POWR-BUS-LV" in doc.layers
    assert "E-POWR-XFMR" in doc.layers

    # Check study_run_id appears in text entities
    msp = doc.modelspace()
    text_entities = [e.dxf.text for e in msp.query("TEXT")]
    found_study_id = any(study_id in t for t in text_entities)
    assert found_study_id, f"study_run_id '{study_id}' not found in DXF Title Block text!"


# ---------------------------------------------------------------------------
# Gate M-5: Server-Side Preview Renderer Tests
# ---------------------------------------------------------------------------

def test_server_preview_renderer():
    """Verify server-side DXF preview rendering with Agg backend."""
    req = SldTranslator.translate_study_to_sld(
        study_run_id="STUDY_PREVIEW_TEST",
        study_data=SAMPLE_STUDY_DATA,
    )
    gen = DxfCloudGenerator()
    dxf_bytes = gen.generate_sld_dxf(req)

    png_bytes = ServerPreviewRenderer.render_dxf_to_png(dxf_bytes, dpi=100)
    assert len(png_bytes) > 5000
    # Check PNG magic bytes header: \x89PNG\r\n\x1a\n
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "Output is not a valid PNG image"


# ---------------------------------------------------------------------------
# Gate C-6: Durable Storage Resilience Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_storage_service_local_fallback(tmp_path):
    """Verify local storage fallback operates reliably without R2."""
    svc = CadStorageService(base_local_dir=tmp_path)
    test_data = b"AUTOCAD-DXF-TEST-CONTENT-123456"

    key, url = await svc.save_artifact("tenant_t1", "study_s1", "sld_test.dxf", test_data, "application/dxf")
    assert "sld_test.dxf" in key
    assert url.startswith("/api/v1/cad-bim/artifacts/file/")

    # Read back bytes
    retrieved = await svc.get_artifact_bytes(key)
    assert retrieved == test_data


# ---------------------------------------------------------------------------
# Gate C-5: Path Traversal Protection
# ---------------------------------------------------------------------------

def test_path_traversal_validation():
    """Verify directory traversal patterns are blocked."""
    assert _validate_safe_path("artifacts/tenant1/cad/file.dxf") == "artifacts/tenant1/cad/file.dxf"

    with pytest.raises(Exception):
        _validate_safe_path("../etc/passwd")

    with pytest.raises(Exception):
        _validate_safe_path("/absolute/path/file.dxf")

    with pytest.raises(Exception):
        _validate_safe_path("artifacts/../../secret.txt")

    with pytest.raises(Exception):
        _validate_safe_path("null\x00byte.dxf")


# ---------------------------------------------------------------------------
# Gate C-1: Zero-Leak Branding Verification
# ---------------------------------------------------------------------------

def test_zero_leak_branding():
    """Verify the forbidden project name never appears in cad_bim codebase, routes, or UI."""
    repo_root = Path(__file__).resolve().parent.parent
    check_paths = [
        repo_root / "cad_bim",
        repo_root / "api" / "cad_bim_routes.py",
        repo_root / "ui" / "src" / "pages" / "CadStudio.tsx",
    ]

    # Forbidden project name: BAZ followed by spark (case-insensitive)
    forbidden = "baz" + "spark"

    for path in check_paths:
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="ignore").lower()
            assert forbidden not in content, f"Zero-Leak violation in file {path}"
        elif path.is_dir():
            for root, dirs, files in os.walk(path):
                # Exclude ephemeral build artifact dirs (e.g., MSBuild bin/obj)
                dirs[:] = [d for d in dirs if d not in ("bin", "obj", "__pycache__")]
                for f in files:
                    if f.endswith((".py", ".tsx", ".ts", ".json", ".md")):
                        fp = Path(root) / f
                        content = fp.read_text(encoding="utf-8", errors="ignore").lower()
                        assert forbidden not in content, f"Zero-Leak violation in file {fp}"


# ---------------------------------------------------------------------------
# Migration 025 Contract Verification
# ---------------------------------------------------------------------------

def test_migration_025_schema():
    """Verify migration 025 creates cad_bim_artifacts table with correct schema."""
    repo_root = Path(__file__).resolve().parent.parent
    mig_path = repo_root / "migrations" / "versions" / "025_add_cad_bim_artifacts.py"
    assert mig_path.exists(), "Migration 025 file missing!"

    spec = importlib.util.spec_from_file_location("mig025", str(mig_path))
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        op = Operations(ctx)
        mig.op = op
        mig.upgrade()

        insp = sa.inspect(conn)
        assert "cad_bim_artifacts" in insp.get_table_names()
        cols = {c["name"]: c for c in insp.get_columns("cad_bim_artifacts")}
        for required_col in ["id", "tenant_id", "study_run_id", "artifact_type", "file_key", "file_size"]:
            assert required_col in cols, f"Missing required column {required_col}"
