"""tests/cad_bim/test_revit_advanced.py — Stage 6 Priority 2 Revit Advanced Commands Suite.

Covers every item in the Stage 6 Verification Table:
- test_structural (create_wall, create_floor, create_column, create_beam)
- test_create_sheet
- test_exports (export_dwg, export_pdf, export_ifc, save, save_as, open_document, close_document, zoom_to_fit)
- test_undo_group (TransactionGroup Assimilate + RollBack + composite gating)
- test_parameters (get_parameter, set_parameter, read-only guard, selection/delete)
- test_post_command (PostableCommand passthrough + planner hiding + dual-control approval)
"""

from __future__ import annotations

import math
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cad_bim.contracts.command_registry import get_planner_exposed_commands
from cad_bim.revit import RevitApi, RevitCommandExecutor, RevitExternalEventHandler
from cad_bim.revit.utils import mm_to_ft
from cad_bim.transport import PipeCommandRequest, PipeTargetSoftware


class _FakeParam:
    def __init__(self, value: Any, storage_type: str = "String", read_only: bool = False) -> None:
        self.Value = value
        self.StorageType = storage_type
        self.IsReadOnly = read_only

    def AsValueString(self) -> str:
        return str(self.Value)

    def AsString(self) -> str:
        return str(self.Value)

    def AsDouble(self) -> float:
        return float(self.Value)

    def AsInteger(self) -> int:
        return int(self.Value)

    def Set(self, val: Any) -> None:
        self.Value = val

    def SetValueString(self, val: str) -> bool:
        self.Value = val
        return True


class _FakeElem:
    def __init__(self, eid: int, name: str, **attrs: Any) -> None:
        self.Id = SimpleNamespace(IntegerValue=eid, Value=eid)
        self.Name = name
        self._params: dict[str, _FakeParam] = {
            "Mark": _FakeParam(name, "String", False),
            "RatedVoltage_kV": _FakeParam(13.8, "Double", False),
            "ElementGuid_RO": _FakeParam("LOCKED-GUID", "String", True),
        }
        for k, v in attrs.items():
            setattr(self, k, v)

    def LookupParameter(self, name: str) -> _FakeParam | None:
        return self._params.get(name)


class _FakeTransaction:
    def __init__(self, doc: _FakeRevitAdvDoc, name: str) -> None:
        self.doc = doc
        self.name = name
        self.committed = False
        self.rolled_back = False

    def Start(self) -> None:
        return None

    def Commit(self) -> None:
        self.committed = True

    def RollBack(self) -> None:
        self.rolled_back = True


class _FakeTransactionGroup:
    def __init__(self, doc: _FakeRevitAdvDoc, name: str) -> None:
        self.doc = doc
        self.name = name
        self.assimilated = False
        self.rolled_back = False
        self._snap = len(doc._elements)

    def Start(self) -> None:
        self._snap = len(self.doc._elements)

    def Assimilate(self) -> None:
        self.assimilated = True

    def RollBack(self) -> None:
        self.rolled_back = True
        self.doc._elements = self.doc._elements[: self._snap]


class _FakeRevitAdvDoc:
    def __init__(self, tmp_path: Path | None = None) -> None:
        self.Title = "Substation_Adv_Model.rvt"
        self.PathName = str(tmp_path / "Substation_Adv_Model.rvt") if tmp_path else ""
        self.IsWorkshared = True
        self._seq = 300
        self._elements: list[_FakeElem] = [_FakeElem(501, "SWGR-MAIN")]
        self.transaction_groups: list[_FakeTransactionGroup] = []
        self.exported_files: list[str] = []
        self.closed = False
        self.saved = False

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def create_transaction(self, name: str) -> _FakeTransaction:
        return _FakeTransaction(self, name)

    def create_transaction_group(self, name: str) -> _FakeTransactionGroup:
        tg = _FakeTransactionGroup(self, name)
        self.transaction_groups.append(tg)
        return tg

    def get_element_by_int(self, eid: int) -> _FakeElem | None:
        return next((e for e in self._elements if e.Id.IntegerValue == eid), None)

    def delete_element_by_int(self, eid: int) -> bool:
        before = len(self._elements)
        self._elements = [e for e in self._elements if e.Id.IntegerValue != eid]
        return len(self._elements) < before

    def create_wall(self, *, start_xyz, end_xyz, height_ft: float, level_id, structural: bool):
        el = _FakeElem(self._next_id(), "SubstationWall", start_xyz=start_xyz, end_xyz=end_xyz, height_ft=height_ft, structural=structural)
        self._elements.append(el)
        return el

    def create_floor(self, *, points_xyz, level_id):
        el = _FakeElem(self._next_id(), "SwitchroomSlab", points_xyz=points_xyz, level_id=level_id)
        self._elements.append(el)
        return el

    def create_column(self, *, location_xyz, height_ft: float, column_type: str, level_id):
        el = _FakeElem(self._next_id(), f"Col_{column_type}", location_xyz=location_xyz, height_ft=height_ft)
        self._elements.append(el)
        return el

    def create_beam(self, *, start_xyz, end_xyz, beam_type: str, level_id):
        el = _FakeElem(self._next_id(), f"Beam_{beam_type}", start_xyz=start_xyz, end_xyz=end_xyz)
        self._elements.append(el)
        return el

    def create_sheet(self, *, titleblock_name: str, sheet_number: str, sheet_name: str, view_id):
        el = _FakeElem(
            self._next_id(),
            sheet_name,
            SheetNumber=sheet_number,
            SheetName=sheet_name,
            titleblock_name=titleblock_name,
            view_id=view_id,
        )
        self._elements.append(el)
        return el

    def export_file(self, *, filepath: str, fmt: str, view_id):
        del view_id
        Path(filepath).write_text(f"EXPORTED_{fmt.upper()}", encoding="utf-8")
        self.exported_files.append(filepath)
        return True

    def Save(self) -> None:
        self.saved = True
        if self.PathName:
            Path(self.PathName).write_text("RVT_SAVED", encoding="utf-8")

    def SaveAs(self, path: str) -> None:
        Path(path).write_text("RVT_SAVEAS", encoding="utf-8")
        self.PathName = path
        self.saved = True

    def Close(self, save_changes: bool = False) -> None:
        del save_changes
        self.closed = True


class _FakeUIApp:
    def __init__(self, doc: _FakeRevitAdvDoc) -> None:
        self.posted_commands: list[str] = []
        self.opened_paths: list[str] = []
        self.selected_ids: list[int] = []
        self.zoomed = False
        outer = self

        class _UIDoc:
            Document = doc

            @staticmethod
            def zoom_to_fit():
                outer.zoomed = True

            @staticmethod
            def set_selection(ids: list[int]):
                outer.selected_ids = list(ids)

            @staticmethod
            def get_selection():
                return list(outer.selected_ids)

        self.ActiveUIDocument = _UIDoc()
        self.MainWindowHandle = 0

    def post_command(self, cmd: str) -> None:
        self.posted_commands.append(cmd)

    def open_document(self, path: str) -> None:
        self.opened_paths.append(path)


def _make_executor(tmp_path: Path | None = None):
    doc = _FakeRevitAdvDoc(tmp_path=tmp_path)
    uiapp = _FakeUIApp(doc)
    revit_api = RevitApi(uiapp=uiapp, require_main_thread=False)
    handler = RevitExternalEventHandler(revit_api)
    handler.register_external_event(
        SimpleNamespace(Raise=lambda: threading.Thread(target=handler.execute_pending, args=(uiapp,), daemon=True).start())
    )
    return RevitCommandExecutor(handler), doc, uiapp


async def _exec(executor: RevitCommandExecutor, action: str, params: dict[str, Any] | None = None, **kw: Any):
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.REVIT,
        action=action,
        params=params or {},
        **kw,
    )
    resp = await executor.dispatch(req)
    assert resp.success is True, f"{action} failed: {resp.error}"
    return resp.data


@pytest.mark.asyncio
async def test_structural():
    executor, _doc, _ui = _make_executor()
    wall = await _exec(executor, "create_wall", {"x1": 0, "y1": 0, "x2": 6096, "y2": 0, "height": 3500})
    assert math.isclose(wall["length_mm"], 6096.0, rel_tol=1e-4)
    assert wall["height_mm"] == 3500.0

    floor = await _exec(
        executor,
        "create_floor",
        {"points": [[0, 0], [5000, 0], [5000, 4000], [0, 4000]]},
    )
    assert floor["vertex_count"] == 4

    col = await _exec(executor, "create_column", {"location_point": [3048, 3048, 0], "height": 4000, "column_type": "UC305"})
    assert col["height_mm"] == 4000.0

    beam = await _exec(
        executor,
        "create_beam",
        {"start_point": [0, 0, 4000], "end_point": [3048, 0, 4000], "beam_type": "UB406"},
    )
    assert math.isclose(beam["length_mm"], 3048.0, rel_tol=1e-4)


@pytest.mark.asyncio
async def test_create_sheet():
    executor, _doc, _ui = _make_executor()
    res = await _exec(
        executor,
        "create_sheet",
        {
            "titleblock_name": "A1 Metric",
            "sheet_number": "E-101",
            "sheet_name": "Substations Electrical Layout",
            "view_id": 10,
        },
    )
    assert res["number"] == "E-101"
    assert res["name"] == "Substations Electrical Layout"
    assert res["view_placed"] is True


@pytest.mark.asyncio
async def test_exports(tmp_path: Path):
    executor, doc, ui = _make_executor(tmp_path=tmp_path)
    for action, ext in [("export_dwg", "dwg"), ("export_pdf", "pdf"), ("export_ifc", "ifc")]:
        out = tmp_path / f"substation.{ext}"
        res = await _exec(executor, action, {"filepath": str(out)})
        assert res["exported"] is True
        assert res["format"] == ext
        assert out.exists()

    await _exec(executor, "zoom_to_fit")
    assert ui.zoomed is True

    rvt_file = tmp_path / "Substation_Adv_Model.rvt"
    await _exec(
        executor,
        "save_as",
        {"filepath": str(rvt_file)},
        approved=True,
        file_path=str(rvt_file),
        project_root=str(tmp_path),
    )
    assert rvt_file.exists()

    await _exec(
        executor,
        "open_document",
        {"filepath": str(rvt_file)},
        approved=True,
        file_path=str(rvt_file),
        project_root=str(tmp_path),
    )
    assert str(rvt_file) in ui.opened_paths

    await _exec(
        executor,
        "close_document",
        {"save_changes": False},
        approved=True,
        file_path=str(rvt_file),
        project_root=str(tmp_path),
    )
    assert doc.closed is True


@pytest.mark.asyncio
async def test_undo_group():
    executor, doc, _ui = _make_executor()
    res = await _exec(
        executor,
        "undo_group",
        {
            "name": "Build Switchroom Frame",
            "actions": [
                {"action": "create_wall", "params": {"x1": 0, "y1": 0, "x2": 3000, "y2": 0}},
                {"action": "set_parameter", "params": {"element_id": 501, "name": "Mark", "value": "SWGR-A"}},
            ],
        },
        approved=True,
    )
    assert res["executed"] == 2
    assert res["assimilated"] is True
    assert doc.transaction_groups[-1].assimilated is True

    # Failure in second sub-action rolls back the entire TransactionGroup
    before_len = len(doc._elements)
    fail_resp = await executor.dispatch(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.REVIT,
            action="undo_group",
            params={
                "name": "Failing Group",
                "actions": [
                    {"action": "create_wall", "params": {"x1": 0, "y1": 0, "x2": 1000, "y2": 0}},
                    {"action": "set_parameter", "params": {"element_id": 999999, "name": "Mark", "value": "X"}},
                ],
            },
            approved=True,
        )
    )
    assert fail_resp.success is False
    assert doc.transaction_groups[-1].rolled_back is True
    assert len(doc._elements) == before_len


@pytest.mark.asyncio
async def test_parameters():
    executor, doc, _ui = _make_executor()
    val = await _exec(executor, "get_parameter", {"element_id": 501, "name": "RatedVoltage_kV"})
    assert val["value"] == 13.8

    await _exec(executor, "set_parameter", {"element_id": 501, "name": "RatedVoltage_kV", "value": 33.0})
    after = await _exec(executor, "get_parameter", {"element_id": 501, "name": "RatedVoltage_kV"})
    assert after["value"] == 33.0

    # Read-only parameter must reject mutation
    ro_resp = await executor.dispatch(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.REVIT,
            action="set_parameter",
            params={"element_id": 501, "name": "ElementGuid_RO", "value": "HACK"},
        )
    )
    assert ro_resp.success is False
    assert ro_resp.error.code == "PARAMETER_READ_ONLY"

    # Selection & Delete gated check
    await _exec(executor, "select_elements", {"element_ids": [501]})
    sel = await _exec(executor, "get_selection")
    assert sel["count"] == 1 and sel["elements"][0]["id"] == 501

    wall = await _exec(executor, "create_wall", {"x1": 0, "y1": 0, "x2": mm_to_ft(1000.0), "y2": 0})
    await _exec(
        executor,
        "delete_entity",
        {"element_id": wall["id"]},
        approved=True,
        undo_group_active=True,
    )
    assert doc.get_element_by_int(wall["id"]) is None


@pytest.mark.asyncio
async def test_post_command():
    assert "post_command" not in get_planner_exposed_commands()
    executor, _doc, ui = _make_executor()

    denied = await executor.dispatch(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.REVIT,
            action="post_command",
            params={"postable_command": "Default3DView"},
            approved=False,
        )
    )
    assert denied.success is False
    assert denied.error.code == "COMMAND_CONTRACT_VIOLATION"

    res = await _exec(
        executor,
        "post_command",
        {"postable_command": "Default3DView"},
        approved=True,
    )
    assert res["queued"] is True
    assert ui.posted_commands == ["Default3DView"]
