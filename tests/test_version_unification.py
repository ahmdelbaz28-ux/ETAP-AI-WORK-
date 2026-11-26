"""Verify single-source-of-truth VERSION alignment across manifests and APIs (Track A.3)."""

from __future__ import annotations

from pathlib import Path

from scripts.sync_version import read_canonical_version, sync_all


def test_version_sync_has_zero_drift():
    drifted = sync_all(check_only=True)
    assert drifted == [], f"Version drift detected: {drifted}"


def test_shared_handlers_and_health_use_canonical_version():
    from api.health import HealthResponse
    from api.shared_handlers import VERSION

    canonical = read_canonical_version()
    assert canonical == VERSION

    repo_root = Path(__file__).resolve().parent.parent
    health_src = (repo_root / "api" / "health.py").read_text(encoding="utf-8")
    assert '"version": "1.0.0"' not in health_src
    assert 'version="1.0.0"' not in health_src
