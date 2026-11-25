"""tests/cad_bim/test_revit_commands.py — Stage 5 Revit BIM Priority 1 Verification Suite.

Covers every item in the Stage 5 Verification Table:
- test_get_info
- test_list_elements
- test_list_aux (list_levels, list_views, list_grids)
- test_create_conduit_run
- test_place_family
- test_place_hosted
- test_create_level_grid
- test_unit_conversion (mm -> feet and feet -> mm at exact 304.8 ratio)
- test_transaction_rollback (mid-command conduit failure leaves zero partial elements)
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from cad_bim.revit import (
    RevitApi,
    RevitCommandExecutor,
    RevitExternalEventHandler,
)
from cad_bim.revit.utils import ft_to_mm, mm_to_ft, xyz_from_mm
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


class _FakeRevitElement:
    def __init__(
        self,
        elem_id: int,
        name: str,
        category_name: str,
        built_in_category: str = "",
        **extras: Any,
    ) -> None:
        self.Id = SimpleNamespace(IntegerValue=elem_id, Value=elem_id)
        self.Name = name
        self.Category = SimpleNamespace(Name=category_name)
        self.built_in_category = built_in_category or category_name
        self._params: dict[str, _FakeParam] = {}
        for k, v in extras.items():
            setattr(self, k, v)

    def LookupParameter(self, name: str) -> _FakeParam | None:
        return self._params.get(name)

    def set_parameter(self, name: str, value: Any) -> None:
        if name not in self._params:
            st = "Double" if isinstance(value, float) else "Integer" if isinstance(value, int) else "String"
            self._params[name] = _FakeParam(value, storage_type=st)
        else:
            self._params[name].Set(value)


class _FakeTransaction:
    def __init__(self, doc: _FakeRevitBIMDoc, name: str) -> None:
        self.doc = doc
        self.name = name
        self.committed = False
        self.rolled_back = False
        self._snap: tuple[int, int, int] = (0, 0, 0)

    def Start(self) -> None:
        self._snap = (len(self.doc._elements), len(self.doc._levels), len(self.doc._grids))

    def Commit(self) -> None:
        self.committed = True

    def RollBack(self) -> None:
        self.rolled_back = True
        e_len, l_len, g_len = self._snap
        self.doc._elements = self.doc._elements[:e_len]
        self.doc._levels = self.doc._levels[:l_len]
        self.doc._grids = self.doc._grids[:g_len]


class _FakeRevitBIMDoc:
    def __init__(self, *, fail_mid_conduit: bool = False) -> None:
        self.Title = "Electrical_Plant_33kV.rvt"
        self.PathName = r"C:\BIM\Electrical_Plant_33kV.rvt"
        self.IsWorkshared = False
        self._next_id = 100
        self._fail_mid_conduit = fail_mid_conduit
        self.transactions: list[_FakeTransaction] = []

        self._levels = [
            _FakeRevitElement(1, "Level 0 - Ground", "Levels", Elevation=0.0),
            _FakeRevitElement(2, "Level 1 - Switchgear", "Levels", Elevation=mm_to_ft(4500.0)),
        ]
        self._views = [
            _FakeRevitElement(10, "Level 0 Power Plan", "Views", IsTemplate=False, ViewType="FloorPlan"),
            _FakeRevitElement(11, "Template Power Plan", "Views", IsTemplate=True, ViewType="FloorPlan"),
        ]
        self._grids = [
            _FakeRevitElement(20, "A", "Grids"),
        ]
        self._elements: list[_FakeRevitElement] = [
            _FakeRevitElement(50, "LV-MDB-01", "Electrical Equipment", "OST_ElectricalEquipment"),
            _FakeRevitElement(51, "XFMR-2500kVA", "Electrical Equipment", "OST_ElectricalEquipment"),
            _FakeRevitElement(52, "Switchroom Wall", "Walls", "OST_Walls", level_id=1),
        ]

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def create_transaction(self, name: str) -> _FakeTransaction:
        tr = _FakeTransaction(self, name)
        self.transactions.append(tr)
        return tr

    def iter_elements(self, category: str | None = None):
        del category
        return list(self._elements)

    def iter_levels(self):
        return list(self._levels)

    def iter_views(self):
        return list(self._views)

    def iter_grids(self):
        return list(self._grids)

    def create_conduit_run(self, *, start_xyz, end_xyz, diameter_ft: float, system_type: str, level_id: int | None):
        conduit = _FakeRevitElement(
            self._new_id(),
            f"Conduit_{system_type or 'Power'}",
            "Conduits",
            "OST_Conduit",
            start_xyz=start_xyz,
            end_xyz=end_xyz,
            diameter_ft=diameter_ft,
            system_type=system_type,
            level_id=level_id or 1,
        )
        self._elements.append(conduit)
        if self._fail_mid_conduit:
            raise RuntimeError("Simulated mid-transaction Revit conduit routing failure")
        return conduit

    def place_family_instance(self, *, family_name: str, symbol_name: str, family_file_path: str | None, xyz):
        del family_file_path
        inst = _FakeRevitElement(
            self._new_id(),
            symbol_name or family_name,
            "Electrical Equipment",
            "OST_ElectricalEquipment",
            family_name=family_name,
            symbol_name=symbol_name,
            xyz=xyz,
        )
        self._elements.append(inst)
        return inst

    def place_family_instance_hosted(self, *, family_name: str, symbol_name: str, host_id: int | None, xyz):
        host = next((e for e in self._elements if e.Id.IntegerValue == host_id), None)
        inst = _FakeRevitElement(
            self._new_id(),
            symbol_name or family_name,
            "Fire Alarm Devices",
            "OST_FireAlarmDevices",
            family_name=family_name,
            symbol_name=symbol_name,
            host_id=host_id,
            level_id=getattr(host, "level_id", None) if host else None,
            xyz=xyz,
        )
        self._elements.append(inst)
        return inst

    def create_level(self, *, name: str, elevation_ft: float):
        lvl = _FakeRevitElement(self._new_id(), name, "Levels", "OST_Levels", Elevation=elevation_ft)
        self._levels.append(lvl)
        return lvl

    def create_grid(self, *, start_xyz, end_xyz, name: str | None):
        g = _FakeRevitElement(
            self._new_id(),
            name or "B",
            "Grids",
            "OST_Grids",
            start_xyz=start_xyz,
            end_xyz=end_xyz,
        )
        self._grids.append(g)
        return g


async def _exec(executor: RevitCommandExecutor, action: str, params: dict[str, Any] | None = None):
    uiapp = executor.event_handler.revit._uiapp
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.REVIT,
        action=action,
        params=params or {},
    )

    import threading

    # Simulate main UI loop draining immediately once ExternalEvent is raised
    def _pump():
        executor.event_handler.execute_pending(uiapp)

    executor.event_handler.register_external_event(SimpleNamespace(Raise=lambda: threading.Thread(target=_pump, daemon=True).start()))
    resp = await executor.dispatch(req)
    assert resp.success is True, f"{action} failed: {resp.error}"
    return resp.data


def _make_executor(*, fail_mid_conduit: bool = False):
    doc = _FakeRevitBIMDoc(fail_mid_conduit=fail_mid_conduit)
    uiapp = SimpleNamespace(ActiveUIDocument=SimpleNamespace(Document=doc), MainWindowHandle=0)
    revit_api = RevitApi(uiapp=uiapp, require_main_thread=False)
    handler = RevitExternalEventHandler(revit_api)
    return RevitCommandExecutor(handler), doc


@pytest.mark.asyncio
async def test_get_info():
    executor, _doc = _make_executor()
    res = await _exec(executor, "get_info")
    assert res["title"] == "Electrical_Plant_33kV.rvt"
    assert res["path"].endswith("Electrical_Plant_33kV.rvt")
    assert res["is_workshared"] is False


@pytest.mark.asyncio
async def test_list_elements():
    executor, _doc = _make_executor()
    res = await _exec(executor, "list_elements", {"category": "OST_ElectricalEquipment", "limit": 1})
    assert res["count"] == 1
    assert res["elements"][0]["name"] == "LV-MDB-01"

    all_eq = await _exec(executor, "list_elements", {"category": "OST_ElectricalEquipment"})
    assert all_eq["count"] == 2


@pytest.mark.asyncio
async def test_list_aux():
    executor, _doc = _make_executor()
    levels = await _exec(executor, "list_levels")
    assert levels["count"] == 2
    assert math.isclose(levels["elements"][1]["elevation_mm"], 4500.0, rel_tol=1e-4)

    views = await _exec(executor, "list_views")
    assert views["count"] == 1  # excludes IsTemplate=True view
    assert views["views"][0]["name"] == "Level 0 Power Plan"

    grids = await _exec(executor, "list_grids")
    assert grids["count"] == 1
    assert grids["elements"][0]["name"] == "A"


@pytest.mark.asyncio
async def test_create_conduit_run():
    executor, doc = _make_executor()
    res = await _exec(
        executor,
        "create_conduit_run",
        {
            "start_point": [0, 0, 0],
            "end_point": [3048, 0, 0],
            "diameter_mm": 32,
            "system_type": "MV Power",
            "level_id": 1,
        },
    )
    assert res["success"] is True
    assert math.isclose(res["length_mm"], 3048.0, rel_tol=1e-4)
    assert res["diameter_mm"] == 32.0
    assert res["iec_standard_size"] is True
    created = doc._elements[-1]
    assert math.isclose(created.diameter_ft, 32.0 / 304.8, rel_tol=1e-6)


@pytest.mark.asyncio
async def test_place_family():
    executor, doc = _make_executor()
    res = await _exec(
        executor,
        "place_family_instance",
        {
            "family": "Switchgear_13_8kV",
            "symbol": "CB_Incomer_1250A",
            "x": 1524.0,
            "y": 3048.0,
            "z": 0.0,
            "parameters": {"Panel_ID": "SWGR-MV-01", "RatedCurrent_A": 1250},
        },
    )
    assert res["success"] is True
    assert res["family"] == "Switchgear_13_8kV"
    assert res["applied_parameters"]["Panel_ID"] == "SWGR-MV-01"
    inst = doc._elements[-1]
    assert inst.xyz.to_mm_tuple() == (1524.0, 3048.0, 0.0)


@pytest.mark.asyncio
async def test_place_hosted():
    executor, _doc = _make_executor()
    res = await _exec(
        executor,
        "place_family_instance_hosted",
        {
            "host_id": 52,
            "family": "JunctionBox_Wall",
            "x": 609.6,
            "y": 0.0,
            "z": 1200.0,
            "parameters": {"CircuitTag": "FA-01"},
        },
    )
    assert res["success"] is True
    assert res["hosted"] is True
    assert res["host_id"] == 52
    assert res["level_id"] == 1


@pytest.mark.asyncio
async def test_create_level_grid():
    executor, _doc = _make_executor()
    lvl = await _exec(executor, "create_level", {"name": "Level 2 - Roof", "elevation_mm": 9000.0})
    assert lvl["name"] == "Level 2 - Roof"
    assert math.isclose(lvl["elevation_mm"], 9000.0, rel_tol=1e-4)

    grid = await _exec(
        executor,
        "create_grid",
        {"start_point": [0, 0], "end_point": [0, 12000], "name": "Grid-B"},
    )
    assert grid["name"] == "Grid-B"


def test_unit_conversion():
    """Verify exact 1 ft = 304.8 mm bidirectional unit conversion."""
    assert math.isclose(mm_to_ft(304.8), 1.0, rel_tol=1e-9)
    assert math.isclose(ft_to_mm(1.0), 304.8, rel_tol=1e-9)
    xyz = xyz_from_mm((3048.0, 1524.0, 609.6))
    assert math.isclose(xyz.X, 10.0, rel_tol=1e-9)
    assert math.isclose(xyz.Y, 5.0, rel_tol=1e-9)
    assert math.isclose(xyz.Z, 2.0, rel_tol=1e-9)
    assert xyz.to_mm_tuple() == (3048.0, 1524.0, 609.6)


@pytest.mark.asyncio
async def test_transaction_rollback():
    """Mid-command failure rolls back create_conduit_run Transaction cleanly."""
    executor, doc = _make_executor(fail_mid_conduit=True)
    initial_count = len(doc._elements)
    uiapp = executor.event_handler.revit._uiapp
    import threading

    executor.event_handler.register_external_event(
        SimpleNamespace(Raise=lambda: threading.Thread(target=executor.event_handler.execute_pending, args=(uiapp,), daemon=True).start())
    )
    resp = await executor.dispatch(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.REVIT,
            action="create_conduit_run",
            params={"start_point": [0, 0, 0], "end_point": [1000, 0, 0], "diameter_mm": 25},
        )
    )
    assert resp.success is False
    assert resp.error is not None
    assert doc.transactions[-1].committed is False
    assert doc.transactions[-1].rolled_back is True
    assert len(doc._elements) == initial_count
