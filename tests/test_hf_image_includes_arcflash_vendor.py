"""tests/test_hf_image_includes_arcflash_vendor.py — every image that copies the engine tree
selectively also copies the vendored IEEE 1584-2018 reference (third_party/arcflash).

Production smoke 2027-01-02: the HF Space image boots `agents/arc_flash_agent.py`, which
imports `fault_analysis.arc_flash_ieee1584`, which imports the vendored `arcflash` package;
without the copy the worker fails to boot (`ModuleNotFoundError: No module named 'arcflash'`).
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAULT = "fault_analysis/ /app/fault_analysis/"
VENDOR = "third_party/arcflash/ /app/third_party/arcflash/"


def test_the_vendored_reference_is_in_the_repository():
    assert (ROOT / "third_party" / "arcflash" / "arcflash" / "ieee_1584" / "calculation.py").is_file()


def test_every_selective_image_copies_the_vendored_reference():
    selective = []
    for path in sorted(ROOT.glob("Dockerfile*")):
        text = path.read_text(encoding="utf-8")
        if FAULT in text:
            selective.append(path.name)
            assert VENDOR in text, f"{path.name} copies fault_analysis/ but not third_party/arcflash/"
    assert "Dockerfile.hf" in selective  # the production Space image is selective
