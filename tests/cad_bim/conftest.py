"""tests/cad_bim/conftest.py — Pytest configuration & --run-integration hook for CAD/BIM suite."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register --run-integration flag to gate live AutoCAD/Revit desktop tests."""
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="Run live AutoCAD/Revit integration tests requiring desktop host software.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: marks tests requiring live desktop AutoCAD/Revit COM/Addin host",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-integration"):
        return
    skip_integration = pytest.mark.skip(reason="Pass --run-integration to execute live CAD/BIM host tests")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)
