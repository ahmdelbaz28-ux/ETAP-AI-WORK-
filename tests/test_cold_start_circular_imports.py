"""tests/test_cold_start_circular_imports.py — Test cold-process import order and canonical system construction."""

import subprocess
import sys


def test_cold_start_import_study_service_first():
    """Verify that importing services.study_service first in a clean process succeeds."""
    code = """
import sys
import services.study_service
from core_model import build_system_from_spec
print("SUCCESS_STUDY_FIRST")
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Failed importing services.study_service first:\nStdout: {result.stdout}\nStderr: {result.stderr}"
    assert "SUCCESS_STUDY_FIRST" in result.stdout


def test_cold_start_import_core_model_builder_first():
    """Verify that importing core_model.build_system_from_spec first in a clean process succeeds."""
    code = """
import sys
from core_model import build_system_from_spec
import services.study_service
print("SUCCESS_BUILDER_FIRST")
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Failed importing core_model first:\nStdout: {result.stdout}\nStderr: {result.stderr}"
    assert "SUCCESS_BUILDER_FIRST" in result.stdout


def test_builder_constructs_canonical_elements_matching_study_service():
    """Verify that build_system_from_spec preserves all buses, lines, transformers, generators, and loads."""
    from core_model.builder import build_system_from_spec
    from core_model.specs import SystemSpec
    from scripts.test_all_engineering_capabilities import CANONICAL_IEEE_9BUS_SYSTEM
    from services.study_service import _build_system_from_spec

    system_via_builder = build_system_from_spec(CANONICAL_IEEE_9BUS_SYSTEM)
    system_via_canonical = _build_system_from_spec(SystemSpec.model_validate(CANONICAL_IEEE_9BUS_SYSTEM))

    assert len(system_via_builder.buses) == len(system_via_canonical.buses) == 9
    assert len(system_via_builder.lines) == len(system_via_canonical.lines) == 6
    assert len(system_via_builder.transformers) == len(system_via_canonical.transformers) == 3
    assert len(system_via_builder.generators) == len(system_via_canonical.generators) == 3
    assert len(system_via_builder.loads) == len(system_via_canonical.loads) == 3

    assert sorted(system_via_builder.buses.keys()) == sorted(system_via_canonical.buses.keys())
    assert [l.line_id for l in system_via_builder.lines] == [l.line_id for l in system_via_canonical.lines]
    assert [t.transformer_id for t in system_via_builder.transformers] == [t.transformer_id for t in system_via_canonical.transformers]
    assert [g.generator_id for g in system_via_builder.generators] == [g.generator_id for g in system_via_canonical.generators]
    assert [ld.load_id for ld in system_via_builder.loads] == [ld.load_id for ld in system_via_canonical.loads]
