"""tests/cad_bim/test_autocad_commands.py — Stage 2 Priority 1 AutoCAD Drawing Commands Suite.

Covers every item in the Stage 2 Verification Table:
- test_draw_line
- test_draw_polyline
- test_draw_circle
- test_draw_arc
- test_draw_text & test_draw_mtext
- test_create_layer
- test_set_active_layer
- test_query_elements
- test_get_entity_info
- test_layer_standards
- test_reconciliation
- test_data_gaps_display
- test_sld_workflow (--run-integration against real AutoCAD COM host)
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from cad_bim.autocad import (
    STANDARD_ELECTRICAL_LAYERS,
    AcadApi,
    AcadApiError,
    AutoCADCommandDispatcher,
)
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.transport import (
    BUILTIN_ADMINISTRATORS_SID,
    AutoCADBridge,
    AutoCADNamedPipeServer,
    PipeCallerPrincipal,
    PipeCommandRequest,
    PipeTargetSoftware,
)


class _FakeLayer:
    def __init__(self, name: str, color: int = 7) -> None:
        self.Name = name
        self.Color = color
        self.Linetype = "Continuous"
        self.Lineweight = -1


class _FakeLayersCollection:
    def __init__(self) -> None:
        self._layers: dict[str, _FakeLayer] = {"0": _FakeLayer("0", 7)}

    def Item(self, name: str) -> _FakeLayer:
        for k, v in self._layers.items():
            if k.lower() == name.lower():
                return v
        raise KeyError(name)

    def Add(self, name: str) -> _FakeLayer:
        if name not in self._layers:
            self._layers[name] = _FakeLayer(name)
        return self._layers[name]

    def __iter__(self):
        return iter(self._layers.values())


class _FakeEntity:
    def __init__(self, handle: str, obj_name: str, layer: str = "0", bounds: tuple | None = None, **attrs: Any) -> None:
        self.Handle = handle
        self.ObjectName = obj_name
        self.Layer = layer
        self.Color = 256
        self.Closed = False
        self.ConstantWidth = 0.0
        self.Height = 2.0
        self.AttachmentPoint = 1
        self._bulges: dict[int, float] = {}
        self._bounds = bounds or ([0.0, 0.0, 0.0], [10.0, 10.0, 0.0])
        for k, v in attrs.items():
            setattr(self, k, v)

    def SetBulge(self, idx: int, value: float) -> None:
        self._bulges[idx] = value

    def GetBoundingBox(self):
        return self._bounds


class _FakeModelSpace:
    def __init__(self, doc: _FakeDocument) -> None:
        self._doc = doc
        self._entities: list[_FakeEntity] = []
        self._seq = 100

    def _next_handle(self) -> str:
        self._seq += 1
        return f"H{self._seq:X}"

    def _add(self, ent: _FakeEntity) -> _FakeEntity:
        self._entities.append(ent)
        self._doc._handles[ent.Handle] = ent
        return ent

    def AddLine(self, start, end) -> _FakeEntity:
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbLine",
                layer=self._doc.ActiveLayer.Name,
                bounds=(list(start), list(end)),
                start=start,
                end=end,
            )
        )

    def AddLightWeightPolyline(self, flat_vertices) -> _FakeEntity:
        pts = [(flat_vertices[i], flat_vertices[i + 1]) for i in range(0, len(flat_vertices), 2)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbPolyline",
                layer=self._doc.ActiveLayer.Name,
                bounds=([min(xs), min(ys), 0.0], [max(xs), max(ys), 0.0]),
                vertices=pts,
            )
        )

    def AddCircle(self, center, radius: float) -> _FakeEntity:
        cx, cy, cz = center
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbCircle",
                layer=self._doc.ActiveLayer.Name,
                bounds=([cx - radius, cy - radius, cz], [cx + radius, cy + radius, cz]),
                center=center,
                radius=radius,
            )
        )

    def AddArc(self, center, radius: float, start_rad: float, end_rad: float) -> _FakeEntity:
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbArc",
                layer=self._doc.ActiveLayer.Name,
                center=center,
                radius=radius,
                start_rad=start_rad,
                end_rad=end_rad,
            )
        )

    def AddText(self, text: str, insertion_point, height: float) -> _FakeEntity:
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbText",
                layer=self._doc.ActiveLayer.Name,
                TextString=text,
                Height=height,
                insertion_point=insertion_point,
            )
        )

    def AddMText(self, insertion_point, width: float, text: str) -> _FakeEntity:
        return self._add(
            _FakeEntity(
                self._next_handle(),
                "AcDbMText",
                layer=self._doc.ActiveLayer.Name,
                Contents=text,
                Width=width,
                insertion_point=insertion_point,
            )
        )

    def __iter__(self):
        return iter(self._entities)


class _FakeDocument:
    def __init__(self) -> None:
        self.Name = "stage2_test.dwg"
        self.FullName = r"C:\Projects\stage2_test.dwg"
        self.Layers = _FakeLayersCollection()
        self.ActiveLayer = self.Layers.Item("0")
        self._handles: dict[str, _FakeEntity] = {}
        self.ModelSpace = _FakeModelSpace(self)

    def GetVariable(self, name: str) -> int:
        return {"MEASUREMENT": 1, "INSUNITS": 4}[name]

    def HandleToObject(self, handle: str) -> _FakeEntity:
        if handle not in self._handles:
            raise KeyError(handle)
        return self._handles[handle]


def _make_dispatcher() -> tuple[AutoCADCommandDispatcher, _FakeDocument]:
    doc = _FakeDocument()
    app = SimpleNamespace(Name="AutoCAD", Version="24.3", ActiveDocument=doc, HWND=0)
    return AutoCADCommandDispatcher(AcadApi(app_instance=app)), doc


async def _dispatch(dispatcher: AutoCADCommandDispatcher, action: str, params: dict[str, Any]):
    req = PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action=action, params=params)
    resp = await dispatcher.dispatch(req)
    assert resp.success is True, f"{action} failed: {resp.error}"
    return resp.data


@pytest.mark.asyncio
async def test_draw_line():
    dispatcher, doc = _make_dispatcher()
    await _dispatch(dispatcher, "create_layer", {"name": "E-POWR-FEED", "color_index": 4})
    res = await _dispatch(
        dispatcher,
        "draw_line",
        {"start_point": [0, 0, 0], "end_point": [50, 0, 0], "layer": "E-POWR-FEED", "color": 4},
    )
    assert res["handle"]
    assert res["layer"] == "E-POWR-FEED"
    ent = doc.HandleToObject(res["handle"])
    assert ent.Color == 4
    assert ent.start == (0.0, 0.0, 0.0)
    assert ent.end == (50.0, 0.0, 0.0)


@pytest.mark.asyncio
async def test_draw_polyline():
    dispatcher, doc = _make_dispatcher()
    res = await _dispatch(
        dispatcher,
        "draw_polyline",
        {
            "vertices": [[0, 0], [30, 0], [30, 20], [0, 20]],
            "closed": True,
            "const_width": 0.8,
            "bulges": {0: 0.25},
        },
    )
    ent = doc.HandleToObject(res["handle"])
    assert ent.Closed is True
    assert ent.ConstantWidth == 0.8
    assert ent._bulges[0] == 0.25
    assert res["vertex_count"] == 4


@pytest.mark.asyncio
async def test_draw_circle():
    dispatcher, doc = _make_dispatcher()
    await _dispatch(dispatcher, "create_layer", {"name": "E-POWR-XFMR", "color_index": 6})
    res = await _dispatch(
        dispatcher,
        "draw_circle",
        {"center": [25.0, 40.0, 0.0], "radius": 4.0, "layer": "E-POWR-XFMR"},
    )
    ent = doc.HandleToObject(res["handle"])
    assert ent.layer if hasattr(ent, "layer") else ent.Layer == "E-POWR-XFMR"
    assert ent.center == (25.0, 40.0, 0.0)
    assert ent.radius == 4.0


@pytest.mark.asyncio
async def test_draw_arc():
    dispatcher, doc = _make_dispatcher()
    res = await _dispatch(
        dispatcher,
        "draw_arc",
        {"center": [10.0, 10.0], "radius": 5.0, "start_angle_deg": 0.0, "end_angle_deg": 180.0},
    )
    ent = doc.HandleToObject(res["handle"])
    assert math.isclose(ent.start_rad, 0.0, abs_tol=1e-6)
    assert math.isclose(ent.end_rad, math.pi, rel_tol=1e-6)


@pytest.mark.asyncio
async def test_draw_mtext():
    dispatcher, doc = _make_dispatcher()
    res_t = await _dispatch(
        dispatcher,
        "draw_text",
        {"text": "BUS-MV1", "insertion_point": [5.0, 5.0], "height": 2.5},
    )
    assert doc.HandleToObject(res_t["handle"]).TextString == "BUS-MV1"

    res_mt = await _dispatch(
        dispatcher,
        "draw_mtext",
        {
            "text": "13.8 kV Main Busbar\n1200 A",
            "insertion_point": [10.0, 20.0, 0.0],
            "width": 60.0,
            "height": 2.2,
            "attachment": 1,
        },
    )
    ent = doc.HandleToObject(res_mt["handle"])
    assert ent.Contents == "13.8 kV Main Busbar\n1200 A"
    assert ent.Width == 60.0
    assert ent.Height == 2.2
    assert ent.AttachmentPoint == 1


@pytest.mark.asyncio
async def test_create_layer():
    dispatcher, _doc = _make_dispatcher()
    first = await _dispatch(
        dispatcher,
        "create_layer",
        {"name": "E-POWR-BUS-MV", "color_index": 1, "linetype": "Continuous", "lineweight": 50},
    )
    assert first["existed"] is False
    assert first["color_index"] == 1

    # Idempotent second call reports existed=True without error
    second = await _dispatch(dispatcher, "create_layer", {"name": "E-POWR-BUS-MV"})
    assert second["existed"] is True
    assert second["color_index"] == 1


@pytest.mark.asyncio
async def test_set_active_layer():
    dispatcher, doc = _make_dispatcher()
    await _dispatch(dispatcher, "create_layer", {"name": "E-POWR-SWGR", "color_index": 3})
    res = await _dispatch(dispatcher, "set_active_layer", {"name": "E-POWR-SWGR"})
    assert res["active_layer"] == "E-POWR-SWGR"
    assert doc.ActiveLayer.Name == "E-POWR-SWGR"

    with pytest.raises(AcadApiError, match="LAYER_NOT_FOUND"):
        dispatcher.acad.set_active_layer("NON_EXISTENT_LAYER")


@pytest.mark.asyncio
async def test_query_elements():
    dispatcher, _doc = _make_dispatcher()
    await _dispatch(dispatcher, "create_layer", {"name": "L1"})
    await _dispatch(dispatcher, "create_layer", {"name": "L2"})
    await _dispatch(dispatcher, "draw_line", {"start_point": [0, 0], "end_point": [10, 0], "layer": "L1"})
    await _dispatch(dispatcher, "draw_line", {"start_point": [0, 5], "end_point": [10, 5], "layer": "L1"})
    await _dispatch(dispatcher, "draw_circle", {"center": [5, 5], "radius": 2.0, "layer": "L2"})

    q_l1 = await _dispatch(dispatcher, "query_elements", {"layer": "L1", "limit": 1})
    assert q_l1["count"] == 1
    assert q_l1["elements"][0]["layer"] == "L1"
    assert q_l1["elements"][0]["type"] == "Line"

    q_circle = await _dispatch(dispatcher, "query_elements", {"entity_type": "Circle"})
    assert q_circle["count"] == 1
    assert q_circle["elements"][0]["layer"] == "L2"


@pytest.mark.asyncio
async def test_get_entity_info():
    dispatcher, _doc = _make_dispatcher()
    created = await _dispatch(
        dispatcher,
        "draw_circle",
        {"center": [10.0, 20.0, 0.0], "radius": 5.0, "layer": "0", "color": 3},
    )
    summary = await _dispatch(dispatcher, "get_entity_info", {"handle": created["handle"]})
    assert summary["handle"] == created["handle"]
    assert summary["type"] == "Circle"
    assert summary["layer"] == "0"
    assert summary["color"] == 3
    assert summary["bounds_min"] == [5.0, 15.0, 0.0]
    assert summary["bounds_max"] == [15.0, 25.0, 0.0]


@pytest.mark.asyncio
async def test_layer_standards():
    assert set(STANDARD_ELECTRICAL_LAYERS.keys()) == set(DxfCloudGenerator.LAYERS.keys())
    dispatcher, doc = _make_dispatcher()
    for name in DxfCloudGenerator.LAYERS:
        res = await _dispatch(dispatcher, "create_layer", {"name": name})
        assert res["color_index"] == DxfCloudGenerator.LAYERS[name]["color"]
        assert doc.Layers.Item(name).Color == DxfCloudGenerator.LAYERS[name]["color"]


@pytest.mark.asyncio
async def test_reconciliation():
    dispatcher, _doc = _make_dispatcher()
    sld_res = await _dispatch(
        dispatcher,
        "draw_sld",
        {
            "study_run_id": "STUDY-RECON-1",
            "buses": [
                {"id": "B-MV", "name": "MV Switchboard", "voltage_kv": 13.8, "voltage_pu": 1.0, "angle_deg": 0.0},
                {"id": "B-LV", "name": "LV MDB", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -2.5},
            ],
            "transformers": [
                {"id": "T-1", "name": "TX1", "from_bus": "B-MV", "to_bus": "B-LV", "rating_mva": 2.5, "primary_kv": 13.8, "secondary_kv": 0.4, "loading_pct": 62.0},
            ],
        },
    )
    by_id = {entry["source_element_id"]: entry for entry in sld_res["reconciliation_map"]}
    assert "B-MV" in by_id and len(by_id["B-MV"]["drawing_entity_handles"]) == 2
    assert "T-1" in by_id and len(by_id["T-1"]["drawing_entity_handles"]) == 4


@pytest.mark.asyncio
async def test_data_gaps_display():
    dispatcher, _doc = _make_dispatcher()
    # Direct P1 gap text marker
    gap_res = await _dispatch(
        dispatcher,
        "draw_text",
        {"text": "", "missing_field": "short_circuit_ka", "insertion_point": [10.0, 10.0]},
    )
    assert gap_res["text"] == "INSUFFICIENT_DATA:short_circuit_ka"
    assert gap_res["layer"] == "E-TEXT-ANNO"

    # SLD missing voltage_kv flags INSUFFICIENT_DATA on ModelSpace without guessing 11.0 kV
    sld_res = await _dispatch(
        dispatcher,
        "draw_sld",
        {"study_run_id": "STUDY-GAP-1", "buses": [{"id": "B-MISSING", "name": "Unknown Bus"}]},
    )
    assert any("INSUFFICIENT_DATA:voltage_kv" in g for g in sld_res["data_gaps"])
    elems = await _dispatch(dispatcher, "query_elements", {"layer": "E-TEXT-ANNO"})
    texts = [
        dispatcher.acad._injected_app.ActiveDocument.HandleToObject(e["handle"]).TextString
        for e in elems["elements"]
        if hasattr(dispatcher.acad._injected_app.ActiveDocument.HandleToObject(e["handle"]), "TextString")
    ]
    assert any("INSUFFICIENT_DATA:voltage_kv" in t for t in texts)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sld_workflow(monkeypatch):
    """Execute full P1 command sequence + SLD rendering against real AutoCAD COM host."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    host_acad = AcadApi(allow_launch=True, visible_on_launch=False)
    host_acad.connect()
    host_acad.get_active_document(wait_ready_sec=20.0)

    dispatcher = AutoCADCommandDispatcher(AcadApi(allow_launch=False))
    server = AutoCADNamedPipeServer(
        pipe_name=r"\\.\pipe\bazspark_autocad_stage2_int",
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
    try:
        bridge = AutoCADBridge(pipe_name=r"\\.\pipe\bazspark_autocad_stage2_int")
        await bridge.connect(principal=admin)

        for action, params in [
            ("create_layer", {"name": "E-POWR-BUS-MV", "color_index": 1}),
            ("set_active_layer", {"name": "E-POWR-BUS-MV"}),
            ("draw_line", {"start_point": [0, 0, 0], "end_point": [40, 0, 0], "layer": "E-POWR-BUS-MV"}),
            ("draw_polyline", {"vertices": [[0, 10], [40, 10]], "layer": "E-POWR-BUS-MV"}),
            ("draw_circle", {"center": [20, 20, 0], "radius": 4.0, "layer": "E-POWR-XFMR"}),
            ("draw_arc", {"center": [20, 30, 0], "radius": 3.0, "start_angle_deg": 0, "end_angle_deg": 180}),
            ("draw_text", {"text": "MV-SWGR", "insertion_point": [2, 2, 0], "height": 2.0, "layer": "E-TEXT-ANNO"}),
            ("draw_mtext", {"text": "INSUFFICIENT_DATA:fault_ka", "insertion_point": [2, 12, 0], "width": 40.0, "height": 2.0, "layer": "E-TEXT-ANNO"}),
            (
                "draw_sld",
                {
                    "study_run_id": "INT-SLD-1",
                    "buses": [
                        {"id": "B1", "name": "Main 13.8kV", "voltage_kv": 13.8, "voltage_pu": 1.0, "angle_deg": 0.0},
                        {"id": "B2", "name": "LV 0.4kV", "voltage_kv": 0.4},
                    ],
                    "transformers": [
                        {"id": "TX1", "name": "T1", "from_bus": "B1", "to_bus": "B2", "rating_mva": 2.0, "primary_kv": 13.8, "secondary_kv": 0.4, "loading_pct": 55.0}
                    ],
                },
            ),
        ]:
            req = PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action=action, params=params)
            resp = await bridge.send_command(req, principal=admin)
            assert resp.success is True, f"Stage 2 live COM action '{action}' failed: {resp.error}"

        q_req = PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="query_elements",
            params={"limit": 50},
        )
        q_resp = await bridge.send_command(q_req, principal=admin)
        assert q_resp.success is True
        assert q_resp.data["count"] >= 9

        first_handle = q_resp.data["elements"][0]["handle"]
        info_req = PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="get_entity_info",
            params={"handle": first_handle},
        )
        info_resp = await bridge.send_command(info_req, principal=admin)
        assert info_resp.success is True
        assert info_resp.data["handle"] == first_handle
        await bridge.disconnect()
    finally:
        server.stop()
        host_acad.disconnect(quit_if_launched=True)
