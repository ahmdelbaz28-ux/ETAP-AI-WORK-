"""tests/cad_bim/test_autocad_advanced.py — Stage 3 Priority 2 AutoCAD Advanced Commands Suite.

Covers every item in the Stage 3 Verification Table:
- test_insert_block
- test_block_attributes
- test_plot_pdf (--run-integration + mock verification)
- test_annotations (hatch, aligned dimension, leader, ellipse, modify, delete)
- test_document_ops (save, save_as, open_document, open_drawing, close_document, zoom_extents, undo_group)
- test_screen_capture
- test_send_command_safety
- test_full_sld_workflow (--run-integration against real AutoCAD 2021 COM)
"""

from __future__ import annotations

import base64
import io
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from cad_bim.autocad import AcadApi, AcadApiError, AutoCADCommandDispatcher
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.transport import (
    BUILTIN_ADMINISTRATORS_SID,
    AutoCADBridge,
    AutoCADNamedPipeServer,
    PipeCallerPrincipal,
    PipeCommandRequest,
    PipeTargetSoftware,
)


class _FakeAttRef:
    def __init__(self, tag: str, value: str) -> None:
        self.TagString = tag
        self.TextString = value


class _FakeDynProp:
    def __init__(self, name: str, value: Any) -> None:
        self.PropertyName = name
        self.Value = value


class _FakeBlockCollection:
    def __init__(self, defs: dict[str, list[str]]) -> None:
        self._defs = defs

    def Item(self, name: str):
        if name not in self._defs:
            raise KeyError(name)
        return self._defs[name]


class _FakeEntity:
    def __init__(self, handle: str, obj_name: str, layer: str = "0", **attrs: Any) -> None:
        self.Handle = handle
        self.ObjectName = obj_name
        self.Layer = layer
        self.Color = 256
        self.Height = 2.0
        self.Rotation = 0.0
        self.PatternScale = 1.0
        self.IsDynamicBlock = False
        self._attrs: list[_FakeAttRef] = []
        self._dyn_props: list[_FakeDynProp] = []
        self._outer_loops: list[Any] = []
        self._deleted = False
        self._doc: _FakeAdvDocument | None = None
        for k, v in attrs.items():
            setattr(self, k, v)

    def GetAttributes(self):
        return list(self._attrs)

    def GetDynamicBlockProperties(self):
        return list(self._dyn_props)

    def AppendOuterLoop(self, loop):
        self._outer_loops.append(loop)

    def Evaluate(self):
        return None

    def Delete(self):
        self._deleted = True
        if self._doc is not None:
            self._doc._handles.pop(self.Handle, None)
            self._doc.ModelSpace._entities = [
                e for e in self._doc.ModelSpace._entities if e.Handle != self.Handle
            ]


class _FakeAdvModelSpace:
    def __init__(self, doc: _FakeAdvDocument) -> None:
        self._doc = doc
        self._entities: list[_FakeEntity] = []
        self._seq = 200

    def _next_handle(self) -> str:
        self._seq += 1
        return f"A{self._seq:X}"

    def _add(self, ent: _FakeEntity) -> _FakeEntity:
        ent._doc = self._doc
        self._entities.append(ent)
        self._doc._handles[ent.Handle] = ent
        return ent

    def AddLine(self, start, end) -> _FakeEntity:
        return self._add(_FakeEntity(self._next_handle(), "AcDbLine", start=start, end=end))

    def AddLightWeightPolyline(self, flat_vertices) -> _FakeEntity:
        return self._add(_FakeEntity(self._next_handle(), "AcDbPolyline", vertices=flat_vertices))

    def AddCircle(self, center, radius: float) -> _FakeEntity:
        return self._add(_FakeEntity(self._next_handle(), "AcDbCircle", center=center, radius=radius))

    def AddArc(self, center, radius: float, s: float, e: float) -> _FakeEntity:
        return self._add(_FakeEntity(self._next_handle(), "AcDbArc", center=center, radius=radius, s=s, e=e))

    def AddEllipse(self, center, major_axis, minor_ratio: float) -> _FakeEntity:
        return self._add(
            _FakeEntity(self._next_handle(), "AcDbEllipse", center=center, major_axis=major_axis, minor_ratio=minor_ratio)
        )

    def AddHatch(self, pattern_type: int, pattern: str, associativity: bool) -> _FakeEntity:
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbHatch",
                pattern_type=pattern_type,
                PatternName=pattern,
                AssociativeObject=associativity,
            )
        )

    def AddDimAligned(self, p1, p2, dim_pt) -> _FakeEntity:
        dist = math.dist(p1, p2)
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbAlignedDimension",
                p1=p1,
                p2=p2,
                dim_pt=dim_pt,
                Measurement=dist,
            )
        )

    def AddText(self, text: str, insertion_point, height: float) -> _FakeEntity:
        return self._add(_FakeEntity(self._next_handle(), "AcDbText", TextString=text, Height=height))

    def AddMText(self, insertion_point, width: float, text: str) -> _FakeEntity:
        return self._add(_FakeEntity(self._next_handle(), "AcDbMText", Contents=text, Width=width))

    def AddLeader(self, points_flat, anno_obj, leader_type: int) -> _FakeEntity:
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbLeader",
                points=points_flat,
                Annotation=anno_obj,
                Type=leader_type,
            )
        )

    def InsertBlock(self, pt, name: str, sx: float, sy: float, sz: float, rot: float) -> _FakeEntity:
        tags = self._doc.Blocks.Item(name)
        ent = _FakeEntity(
            self._next_handle(),
            "AcDbBlockReference",
            Name=name,
            EffectiveName=name,
            insertion_point=pt,
            scale=(sx, sy, sz),
            Rotation=rot,
            IsDynamicBlock=(name == "BREAKER_DYN"),
        )
        ent._attrs = [_FakeAttRef(tag, "") for tag in tags]
        if ent.IsDynamicBlock:
            ent._dyn_props = [_FakeDynProp("BreakerState", "CLOSED")]
        return self._add(ent)

    def __iter__(self):
        return iter(self._entities)


class _FakeLayout:
    def __init__(self, name: str) -> None:
        self.Name = name
        self.ConfigName = ""
        self.CanonicalMediaName = ""
        self.PlotType = 0
        self.UseStandardScale = False
        self.StandardScale = 0
        self.CenterPlot = False


class _FakeLayouts:
    def __init__(self) -> None:
        self._items = {"Model": _FakeLayout("Model")}

    def Item(self, name: str) -> _FakeLayout:
        if name not in self._items:
            raise KeyError(name)
        return self._items[name]


class _FakePlot:
    def PlotToFile(self, path: str, config: str) -> bool:
        del config
        Path(path).write_bytes(b"%PDF-1.4\n%MockPlot\n%%EOF\n")
        return True


class _FakeLayer:
    def __init__(self, name: str, color: int = 7) -> None:
        self.Name = name
        self.Color = color


class _FakeLayers:
    def __init__(self) -> None:
        self._items = {"0": _FakeLayer("0")}

    def Item(self, name: str) -> _FakeLayer:
        return self._items[name]

    def Add(self, name: str) -> _FakeLayer:
        self._items[name] = _FakeLayer(name)
        return self._items[name]

    def __iter__(self):
        return iter(self._items.values())


class _FakeAdvDocument:
    def __init__(self, tmp_path: Path | None = None) -> None:
        self.Name = "stage3_test.dwg"
        self.FullName = str(tmp_path / "stage3_test.dwg") if tmp_path else ""
        self.Layers = _FakeLayers()
        self.ActiveLayer = self.Layers.Item("0")
        self.Blocks = _FakeBlockCollection(
            {
                "CB_MV": ["TAG", "RATING_A"],
                "BREAKER_DYN": ["TAG", "KA_RATING"],
            }
        )
        self.Layouts = _FakeLayouts()
        self.Plot = _FakePlot()
        self._handles: dict[str, _FakeEntity] = {}
        self.ModelSpace = _FakeAdvModelSpace(self)
        self.sent_commands: list[str] = []
        self.undo_marks = 0
        self.closed = False
        self.saved_paths: list[str] = []

    def GetVariable(self, name: str) -> int:
        return {"MEASUREMENT": 1, "INSUNITS": 4}.get(name, 0)

    def SetVariable(self, name: str, value: Any) -> None:
        del name, value

    def HandleToObject(self, handle: str) -> _FakeEntity:
        if handle not in self._handles:
            raise KeyError(handle)
        return self._handles[handle]

    def StartUndoMark(self) -> None:
        self.undo_marks += 1

    def EndUndoMark(self) -> None:
        self.undo_marks = max(0, self.undo_marks - 1)

    def SendCommand(self, cmd: str) -> None:
        self.sent_commands.append(cmd)

    def Save(self) -> None:
        if self.FullName:
            Path(self.FullName).write_text("DWG_DATA", encoding="utf-8")
            self.saved_paths.append(self.FullName)

    def SaveAs(self, path: str) -> None:
        Path(path).write_text("DWG_SAVED_AS", encoding="utf-8")
        self.FullName = path
        self.Name = Path(path).name
        self.saved_paths.append(path)

    def Close(self, save_changes: bool = False) -> None:
        del save_changes
        self.closed = True


class _FakeDocuments:
    def __init__(self, doc: _FakeAdvDocument) -> None:
        self._doc = doc
        self.opened: list[str] = []

    def Open(self, path: str, read_only: bool = False):
        del read_only
        self.opened.append(path)
        self._doc.FullName = path
        self._doc.Name = Path(path).name
        return self._doc


def _make_dispatcher(tmp_path: Path | None = None):
    doc = _FakeAdvDocument(tmp_path=tmp_path)
    app = SimpleNamespace(
        Name="AutoCAD",
        Version="24.3",
        ActiveDocument=doc,
        Documents=_FakeDocuments(doc),
        HWND=0,
        zoom_count=0,
    )

    def _zoom():
        app.zoom_count += 1

    app.ZoomExtents = _zoom
    return AutoCADCommandDispatcher(AcadApi(app_instance=app)), doc, app


async def _run_ok(dispatcher: AutoCADCommandDispatcher, action: str, params: dict[str, Any], **req_kw: Any):
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.AUTOCAD,
        action=action,
        params=params,
        **req_kw,
    )
    resp = await dispatcher.dispatch(req)
    assert resp.success is True, f"{action} failed: {resp.error}"
    return resp.data


@pytest.mark.asyncio
async def test_insert_block():
    dispatcher, doc, _app = _make_dispatcher()
    res = await _run_ok(
        dispatcher,
        "insert_block",
        {
            "block_name": "CB_MV",
            "insertion_point": [20.0, 40.0, 0.0],
            "scale": 2.0,
            "rotation_deg": 90.0,
            "attributes": {"TAG": "CB-101", "RATING_A": "1250A"},
        },
    )
    ent = doc.HandleToObject(res["handle"])
    assert res["name"] == "CB_MV"
    assert ent.scale == (2.0, 2.0, 2.0)
    assert math.isclose(ent.Rotation, math.pi / 2.0, rel_tol=1e-6)
    assert res["attributes"] == {"TAG": "CB-101", "RATING_A": "1250A"}

    alias_res = await _run_ok(
        dispatcher,
        "insert_block_instance",
        {"name": "CB_MV", "position": [30.0, 40.0]},
    )
    assert alias_res["handle"] != res["handle"]


@pytest.mark.asyncio
async def test_block_attributes():
    dispatcher, _doc, _app = _make_dispatcher()
    created = await _run_ok(
        dispatcher,
        "insert_block",
        {
            "block_name": "BREAKER_DYN",
            "insertion_point": [10.0, 10.0],
            "attributes": {"TAG": "CB-DYN", "KA_RATING": "40kA"},
        },
    )
    info = await _run_ok(dispatcher, "get_block_attributes", {"handle": created["handle"]})
    assert info["block_name"] == "BREAKER_DYN"
    assert info["attributes"] == {"TAG": "CB-DYN", "KA_RATING": "40kA"}
    assert info["dynamic_properties"] == {"BreakerState": "CLOSED"}


@pytest.mark.asyncio
async def test_annotations():
    dispatcher, doc, _app = _make_dispatcher()
    ell = await _run_ok(
        dispatcher,
        "draw_ellipse",
        {"center": [50.0, 50.0], "major_axis_vector": [10.0, 0.0], "minor_ratio": 0.5},
    )
    assert doc.HandleToObject(ell["handle"]).minor_ratio == 0.5

    boundary = await _run_ok(
        dispatcher,
        "draw_polyline",
        {"vertices": [[0, 0], [10, 0], [10, 10], [0, 10]], "closed": True},
    )
    hatch = await _run_ok(
        dispatcher,
        "draw_hatch",
        {"boundary_handle": boundary["handle"], "pattern": "ANSI31", "scale": 2.0},
    )
    assert hatch["pattern"] == "ANSI31"
    assert hatch["scale"] == 2.0

    dim = await _run_ok(
        dispatcher,
        "draw_dimension",
        {"start_point": [0, 0, 0], "end_point": [30, 0, 0], "dim_line_point": [15, -5, 0]},
    )
    assert math.isclose(dim["measurement"], 30.0, rel_tol=1e-6)

    leader = await _run_ok(
        dispatcher,
        "draw_leader",
        {"start_point": [10, 10], "end_point": [25, 25], "annotation": "TX-1 2.5 MVA"},
    )
    assert leader["annotation"] == "TX-1 2.5 MVA"

    # Also validate modify_entity + delete_entity gating
    await _run_ok(
        dispatcher,
        "modify_entity",
        {"handle": ell["handle"], "properties": {"color": 1}},
    )
    assert doc.HandleToObject(ell["handle"]).Color == 1

    await _run_ok(
        dispatcher,
        "delete_entity",
        {"handle": ell["handle"]},
        approved=True,
        undo_group_active=True,
    )
    with pytest.raises(AcadApiError, match="ENTITY_NOT_FOUND"):
        dispatcher.acad.get_entity_info(ell["handle"])


@pytest.mark.asyncio
async def test_document_ops(tmp_path: Path):
    dispatcher, doc, app = _make_dispatcher(tmp_path)
    dwg_path = tmp_path / "substation_out.dwg"

    # Must stay within project_root allowlist
    escape_req = PipeCommandRequest(
        target_software=PipeTargetSoftware.AUTOCAD,
        action="save_as",
        params={"filepath": str(tmp_path.parent / "escape.dwg")},
        approved=True,
        file_path=str(tmp_path.parent / "escape.dwg"),
        project_root=str(tmp_path),
    )
    esc_resp = await dispatcher.dispatch(escape_req)
    assert esc_resp.success is False
    assert esc_resp.error.code == "COMMAND_CONTRACT_VIOLATION"

    # Allowed save_as -> save -> open_document -> undo_group -> zoom_extents -> close_document
    saved = await _run_ok(
        dispatcher,
        "save_as",
        {"filepath": str(dwg_path)},
        approved=True,
        file_path=str(dwg_path),
        project_root=str(tmp_path),
    )
    assert saved["saved"] is True
    assert dwg_path.exists()

    saved2 = await _run_ok(
        dispatcher,
        "save",
        {},
        approved=True,
        file_path=str(dwg_path),
        project_root=str(tmp_path),
    )
    assert saved2["saved"] is True

    opened = await _run_ok(
        dispatcher,
        "open_document",
        {"filepath": str(dwg_path)},
        approved=True,
        file_path=str(dwg_path),
        project_root=str(tmp_path),
    )
    assert opened["opened"] is True

    await _run_ok(dispatcher, "undo_group", {"mode": "begin"}, approved=True)
    assert doc.undo_marks == 1
    await _run_ok(dispatcher, "undo_group", {"mode": "commit"}, approved=True)
    assert doc.undo_marks == 0

    await _run_ok(dispatcher, "zoom_extents", {})
    assert app.zoom_count == 1

    closed = await _run_ok(
        dispatcher,
        "close_document",
        {"save_changes": False},
        approved=True,
        file_path=str(dwg_path),
        project_root=str(tmp_path),
    )
    assert closed["closed"] is True
    assert doc.closed is True

    pdf_out = tmp_path / "sheet.pdf"
    plotted = await _run_ok(dispatcher, "plot_pdf", {"filepath": str(pdf_out)})
    assert plotted["plotted"] is True
    assert pdf_out.read_bytes().startswith(b"%PDF-")


@pytest.mark.asyncio
async def test_screen_capture():
    # Create deterministic 20x20 PNG payload and verify ScreenCapture output & approval gate
    img = Image.new("RGB", (20, 20), color=(0, 128, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    expected_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    class _StubCapture:
        @staticmethod
        def capture_window(hwnd=None):
            del hwnd
            return expected_b64

    doc = _FakeAdvDocument()
    app = SimpleNamespace(Name="AutoCAD", Version="24.3", ActiveDocument=doc, HWND=12345)
    dispatcher = AutoCADCommandDispatcher(AcadApi(app_instance=app), screen_capture=_StubCapture)  # type: ignore[arg-type]

    denied = await dispatcher.dispatch(
        PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action="capture_screen", approved=False)
    )
    assert denied.success is False
    assert denied.error.code == "COMMAND_CONTRACT_VIOLATION"

    res = await _run_ok(dispatcher, "capture_screen", {}, approved=True)
    assert res["format"] == "png"
    decoded_bytes = base64.b64decode(res["image_base64"])
    opened_img = Image.open(io.BytesIO(decoded_bytes))
    assert opened_img.size == (20, 20)


@pytest.mark.asyncio
async def test_send_command_safety():
    dispatcher, doc, _app = _make_dispatcher()

    # Unapproved must fail closed
    unapproved = await dispatcher.dispatch(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="send_command",
            params={"command_string": "_.ZOOM _E"},
            approved=False,
        )
    )
    assert unapproved.success is False
    assert unapproved.error.code == "COMMAND_CONTRACT_VIOLATION"

    # >5000 character command must fail validation
    too_long = await dispatcher.dispatch(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="send_command",
            params={"command_string": "A" * 5001},
            approved=True,
        )
    )
    assert too_long.success is False
    assert too_long.error.code == "INVALID_ARGUMENT"

    # Safe approved command executes
    ok = await _run_ok(
        dispatcher,
        "send_command",
        {"command_string": "_.REGEN"},
        approved=True,
    )
    assert ok["queued"] is True
    assert doc.sent_commands[-1] == "_.REGEN\n"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_plot_pdf(monkeypatch, tmp_path: Path):
    """Plot a real AutoCAD Model layout to PDF over Windows Named Pipe + COM."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    host_acad = AcadApi(allow_launch=True, visible_on_launch=False)
    host_acad.connect()
    host_acad.get_active_document(wait_ready_sec=20.0)

    dispatcher = AutoCADCommandDispatcher(AcadApi(allow_launch=False))
    server = AutoCADNamedPipeServer(
        pipe_name=r"\\.\pipe\bazspark_autocad_plot_int",
        dispatcher=dispatcher,
    )
    server.start_background(wait_ready_timeout=5.0)
    admin = PipeCallerPrincipal(
        username="etap_admin",
        sid="S-1-5-21-500",
        group_sids=[BUILTIN_ADMINISTRATORS_SID],
        is_admin=True,
        token_verified=True,
    )
    pdf_path = tmp_path / "real_autocad_plot.pdf"
    try:
        bridge = AutoCADBridge(pipe_name=r"\\.\pipe\bazspark_autocad_plot_int")
        await bridge.connect(principal=admin)
        await bridge.send_command(
            PipeCommandRequest(
                target_software=PipeTargetSoftware.AUTOCAD,
                action="draw_line",
                params={"start_point": [0, 0, 0], "end_point": [100, 50, 0]},
            ),
            principal=admin,
        )
        plot_resp = await bridge.send_command(
            PipeCommandRequest(
                target_software=PipeTargetSoftware.AUTOCAD,
                action="plot_pdf",
                params={"filepath": str(pdf_path)},
                timeout_sec=30.0,
            ),
            principal=admin,
        )
        assert plot_resp.success is True, f"Real plot_pdf failed: {plot_resp.error}"
        assert pdf_path.exists()
        assert pdf_path.read_bytes().startswith(b"%PDF-")
        await bridge.disconnect()
    finally:
        server.stop()
        host_acad.disconnect(quit_if_launched=True)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_full_sld_workflow(monkeypatch, tmp_path: Path):
    """Full Stage 3 E2E SLD + Dimension + Leader + Title Block + Data Gaps + PDF export on real AutoCAD."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    host_acad = AcadApi(allow_launch=True, visible_on_launch=False)
    host_acad.connect()
    host_acad.get_active_document(wait_ready_sec=20.0)

    dispatcher = AutoCADCommandDispatcher(AcadApi(allow_launch=False))
    server = AutoCADNamedPipeServer(
        pipe_name=r"\\.\pipe\bazspark_autocad_stage3_full",
        dispatcher=dispatcher,
    )
    server.start_background(wait_ready_timeout=5.0)
    admin = PipeCallerPrincipal(
        username="etap_admin",
        sid="S-1-5-21-500",
        group_sids=[BUILTIN_ADMINISTRATORS_SID],
        is_admin=True,
        token_verified=True,
    )
    pdf_path = tmp_path / "full_sld_workflow.pdf"
    try:
        bridge = AutoCADBridge(pipe_name=r"\\.\pipe\bazspark_autocad_stage3_full")
        await bridge.connect(principal=admin)

        for action, params, approved in [
            (
                "draw_sld",
                {
                    "study_run_id": "STAGE3-SLD-FULL",
                    "buses": [
                        {"id": "B-MV", "name": "MV 13.8kV", "voltage_kv": 13.8, "voltage_pu": 1.0, "angle_deg": 0.0},
                        {"id": "B-LV", "name": "LV 0.4kV", "voltage_kv": 0.4},
                    ],
                    "transformers": [
                        {
                            "id": "TX-MAIN",
                            "name": "T1",
                            "from_bus": "B-MV",
                            "to_bus": "B-LV",
                            "rating_mva": 2.5,
                            "primary_kv": 13.8,
                            "secondary_kv": 0.4,
                            "loading_pct": 64.0,
                        }
                    ],
                    "branches": [
                        {"id": "F-1", "from_bus": "B-MV", "to_bus": "B-LV", "length_km": 0.15, "current_ka": 0.11}
                    ],
                },
                False,
            ),
            (
                "draw_dimension",
                {"start_point": [20, 40, 0], "end_point": [60, 40, 0], "dim_line_point": [40, 32, 0]},
                False,
            ),
            (
                "draw_leader",
                {"start_point": [40, 80, 0], "end_point": [65, 95, 0], "annotation": "TX-MAIN 2.5MVA"},
                False,
            ),
            (
                "zoom_extents",
                {},
                False,
            ),
            (
                "plot_pdf",
                {"filepath": str(pdf_path)},
                False,
            ),
        ]:
            resp = await bridge.send_command(
                PipeCommandRequest(
                    target_software=PipeTargetSoftware.AUTOCAD,
                    action=action,
                    params=params,
                    approved=approved,
                ),
                principal=admin,
            )
            assert resp.success is True, f"Stage 3 full workflow step '{action}' failed: {resp.error}"

        assert set(DxfCloudGenerator.LAYERS.keys())
        assert pdf_path.exists()
        assert pdf_path.read_bytes().startswith(b"%PDF-")
        await bridge.disconnect()
    finally:
        server.stop()
        host_acad.disconnect(quit_if_launched=True)
