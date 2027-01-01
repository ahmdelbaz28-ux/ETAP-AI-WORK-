"""tests/test_arc_flash_reference_provenance.py — the vendored reference is exactly the recorded one.

The arc flash calculation is the copy of github.com/LiaungYip/arcflash at commit 2a4bd82 kept in
``third_party/arcflash``. A local edit to that copy would silently change every arc flash result,
so every file's SHA-256 is checked against ``third_party/arcflash/PROVENANCE.md``, and the module
that runs is checked to be that copy.
"""

from __future__ import annotations

import gzip
import hashlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "third_party" / "arcflash"
COMMIT = "2a4bd82c6cbbef533f6d7e8f120e212e91a4f7cf"


def _recorded() -> dict[str, str]:
    text = (VENDOR / "PROVENANCE.md").read_text(encoding="utf-8")
    return {
        name: digest
        for digest, name in re.findall(r"^\| `([0-9a-f]{64})` \| `([^`]+)` \|$", text, flags=re.MULTILINE)
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_provenance_record_names_the_commit_and_the_license():
    text = (VENDOR / "PROVENANCE.md").read_text(encoding="utf-8")
    assert COMMIT in text and "github.com/LiaungYip/arcflash" in text
    assert (VENDOR / "LICENSE.txt").read_text(encoding="utf-8").startswith("MIT License")
    assert "Copyright (c) 2022 Li-aung Yip" in (VENDOR / "LICENSE.txt").read_text(encoding="utf-8")


def _vendored_files() -> list[str]:
    """Every file of the vendored copy, by relative path — without the interpreter's bytecode.

    Importing the reference writes ``__pycache__/*.pyc`` next to the sources (CI does it too);
    a ``.pyc`` is derived from a ``.py`` whose hash is checked, so it is not a vendored file.
    """
    return sorted(
        str(p.relative_to(VENDOR))
        for p in VENDOR.rglob("*")
        if p.is_file() and p.name != "PROVENANCE.md" and p.suffix != ".pyc" and "__pycache__" not in p.parts
    )


def test_every_vendored_file_matches_its_recorded_hash():
    recorded = _recorded()
    assert recorded, "PROVENANCE.md lists no files"
    present = _vendored_files()
    assert present == sorted(recorded), (present, sorted(recorded))
    changed = [name for name, digest in recorded.items() if _sha256(VENDOR / name) != digest]
    assert changed == [], f"vendored files changed since commit {COMMIT}: {changed}"


def test_the_reference_that_runs_is_the_vendored_copy():
    import importlib

    importlib.import_module("fault_analysis.arc_flash_ieee1584")  # puts the vendored directory first
    import arcflash
    import arcflash.ieee_1584.calculation
    import arcflash.ieee_1584.cubicle

    for module in (arcflash, arcflash.ieee_1584.calculation, arcflash.ieee_1584.cubicle):
        assert Path(module.__file__).resolve().is_relative_to(VENDOR.resolve()), module.__file__
    assert arcflash.ieee_1584.calculation.Calculation.__module__ == "arcflash.ieee_1584.calculation"


def test_the_reference_commit_is_declared_by_the_binding_layer():
    import fault_analysis.arc_flash_ieee1584 as af

    assert af.REFERENCE_COMMIT == COMMIT
    assert af.REFERENCE_SOURCE == "github.com/LiaungYip/arcflash"


def test_the_spreadsheet_matrix_is_the_recorded_file():
    """144,000 rows calculated with the official IEEE 1584-2018 spreadsheet."""
    path = ROOT / "tests" / "fixtures" / "arc_flash" / "ieee_1584_spreadsheet_results.csv.gz"
    raw = gzip.decompress(path.read_bytes())
    assert hashlib.sha256(raw).hexdigest() == (
        "3afba6df93b989bee7e2837d6ffec0cf9f0e722269216e385efc7dab4819acb9"
    )
    lines = raw.decode("ascii").splitlines()
    assert lines[0] == (
        "EC,V_oc,I_bf,G,D,T,width,height,depth,I_arc_max,E_joules_max,AFB_max,"
        "I_arc_min,E_joules_min,AFB_min"
    )
    assert len(lines) == 144_001


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
