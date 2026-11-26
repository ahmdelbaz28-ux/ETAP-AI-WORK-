"""tests/cad_bim/conftest.py — Pytest configuration & fixtures for CAD/BIM suite."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: marks tests requiring live desktop AutoCAD/Revit COM/Addin host",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    mark_expr = str(config.getoption("-m", default="") or "")
    if config.getoption("--run-integration", default=False) or "integration" in mark_expr:
        return
    skip_integration = pytest.mark.skip(reason="Pass --run-integration or -m integration to execute live CAD/BIM host tests")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)


@pytest.fixture
def revit_project_path() -> Path:
    """Return configured REVIT_PROJECT_PATH or default test_substation.rvt fixture path."""
    raw = os.getenv("REVIT_PROJECT_PATH", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent / "fixtures" / "test_substation.rvt"
