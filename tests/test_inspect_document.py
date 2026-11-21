"""Focused tests for freecad_inspect_document (runner + MCP tool).

These tests run without FreeCAD: the runner is driven by fakes imported from
``tests.test_runner`` and the MCP tool is driven by ``_FakeBridge``.
Real-FreeCAD integration tests are skipped when the freecad console
executable is unavailable.
"""

from __future__ import annotations

import math
from pathlib import Path
from unittest.mock import patch

import pytest

from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import runner
from freecad_mcp.tools import modeling

from tests.test_modeling_tools import _FakeBridge
from tests.test_runner import (
    _FakeDoc,
    _FakePlacement,
    _FakeRotation,
    _FakeShape,
    _FakeVector,
    _install_fake_freecad,
)

DOC_ID = "invdic"


def _make_obj(
    doc,
    name: str,
    type_id: str = "Part::Box",
    *,
    shape=None,
    placement=None,
    inlist=None,
    outlist=None,
    group=None,
):
    """Add an object to the fake document and wire up inspection attributes."""
    obj = doc.addObject(type_id, name)
    obj.Name = name
    obj.Label = name
    if shape is not None:
        obj.Shape = shape
    if placement is not None:
        obj.Placement = placement
    obj.InList = list(inlist or [])
    obj.OutList = list(outlist or [])
    if group is not None:
        obj.Group = list(group)
    return obj


def _saved_doc(monkeypatch, tmp_path, specs):
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": DOC_ID, "workspace": str(tmp_path)})
    for spec in specs:
        _make_obj(
            doc,
            spec["name"],
            spec.get("type_id", "Part::Box"),
            shape=spec.get("shape"),
            placement=spec.get("placement"),
            inlist=spec.get("inlist"),
            outlist=spec.get("outlist"),
            group=spec.get("group"),
        )
    doc.saveAs(str(tmp_path / f"{DOC_ID}.fcstd"))
    return doc


def _inspect(monkeypatch, tmp_path, specs, params=None):
    _saved_doc(monkeypatch, tmp_path, specs)
    return runner._op_inspect_document(
        {
            "document_id": DOC_ID,
            "workspace": str(tmp_path),
            **(params or {}),
        }
    )


# ---------------------------------------------------------------------------
# Runner: document inventory
# ---------------------------------------------------------------------------


def test_inspect_document_empty_document(monkeypatch, tmp_path):
    result = _inspect(monkeypatch, tmp_path, [])
    assert result["ok"] is True
    assert result["op"] == "freecad_inspect_document"
    payload = result["result"]
    assert payload["object_count"] == 0
    assert payload["root_objects"] == []
    assert payload["objects"] == []


def test_inspect_document_multiple_root_objects(monkeypatch, tmp_path):
    specs = [
        {"name": "BoxA", "type_id": "Part::Box", "shape": _FakeShape(volume=50.0)},
        {"name": "BoxB", "type_id": "Part::Box", "shape": _FakeShape(volume=75.0)},
    ]
    result = _inspect(monkeypatch, tmp_path, specs)
    assert result["ok"] is True
    payload = result["result"]
    assert payload["object_count"] == 2
    assert set(payload["root_objects"]) == {"BoxA", "BoxB"}
    names = [o["name"] for o in payload["objects"]]
    assert names == ["BoxA", "BoxB"]  # deterministic, sorted by name
    for o in payload["objects"]:
        assert o["parents"] == []
        assert o["children"] == []
        assert o["group_members"] == []
        assert o["body_membership"] is None
        assert o["geometry"]["shape_type"] == "Solid"
        assert o["geometry"]["volume"] in (50.0, 75.0)


def test_inspect_document_body_with_features(monkeypatch, tmp_path):
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": DOC_ID, "workspace": str(tmp_path)})
    body = doc.addObject("PartDesign::Body", "Body")
    pad = doc.addObject("PartDesign::Pad", "Pad")
    pocket = doc.addObject("PartDesign::Pocket", "Pocket")
    pad.Shape = _FakeShape(volume=10.0)
    pocket.Shape = _FakeShape(volume=5.0)
    pad.InList = [pocket]
    pad.OutList = [body]
    pocket.InList = [body]
    pocket.OutList = [pad]
    body.Group = [pad, pocket]
    doc.saveAs(str(tmp_path / f"{DOC_ID}.fcstd"))

    result = runner._op_inspect_document(
        {"document_id": DOC_ID, "workspace": str(tmp_path)}
    )
    assert result["ok"] is True
    payload = result["result"]
    assert payload["object_count"] == 3
    assert payload["root_objects"] == ["Body"]
    by_name = {o["name"]: o for o in payload["objects"]}
    assert by_name["Body"]["children"] == ["Pad", "Pocket"]
    assert by_name["Body"]["group_members"] == ["Pad", "Pocket"]
    assert by_name["Body"]["body_membership"] is None
    assert by_name["Pad"]["parents"] == ["Body"]
    assert by_name["Pad"]["body_membership"] == "Body"
    assert by_name["Pocket"]["parents"] == ["Body"]
    assert by_name["Pocket"]["body_membership"] == "Body"


def test_inspect_document_object_without_shape(monkeypatch, tmp_path):
    specs = [{"name": "Sketch1", "type_id": "Sketcher::SketchObject"}]
    result = _inspect(monkeypatch, tmp_path, specs)
    assert result["ok"] is True
    payload = result["result"]
    assert payload["object_count"] == 1
    o = payload["objects"][0]
    assert o["name"] == "Sketch1"
    assert o["geometry"] is None
    assert o["inspection_error"] is None  # no shape is not an error


def test_inspect_document_valid_solid_geometry(monkeypatch, tmp_path):
    shape = _FakeShape(volume=1234.5)
    shape.ShapeType = "Solid"
    specs = [{"name": "MainVessel", "shape": shape}]
    result = _inspect(monkeypatch, tmp_path, specs)
    assert result["ok"] is True
    o = result["result"]["objects"][0]
    g = o["geometry"]
    assert g["shape_type"] == "Solid"
    assert g["is_valid"] is True
    assert g["volume"] == 1234.5
    assert g["solid_count"] >= 1
    assert g["bounding_box"] is not None
    assert "xmin" in g["bounding_box"]


def test_inspect_document_zero_volume_wire_not_invalid(monkeypatch, tmp_path):
    wire_shape = _FakeShape(volume=0.0)
    wire_shape.ShapeType = "Wire"
    wire_shape.isValid = lambda: True
    specs = [{"name": "ProcessCoilCenterline", "shape": wire_shape}]
    result = _inspect(monkeypatch, tmp_path, specs)
    assert result["ok"] is True
    o = result["result"]["objects"][0]
    g = o["geometry"]
    assert g["shape_type"] == "Wire"
    assert g["is_valid"] is True
    assert g["volume"] == 0.0


def test_inspect_document_unavailable_geometry_null(monkeypatch, tmp_path):
    class _UnreadableShape:
        """A shape whose every property access raises (mirrors an unreadable shape)."""

        def __getattr__(self, name):
            raise RuntimeError("shape unreadable")

    bad_shape = _UnreadableShape()
    good_shape = _FakeShape(volume=42.0)
    specs = [
        {"name": "BadObj", "shape": bad_shape},
        {"name": "GoodObj", "shape": good_shape},
    ]
    result = _inspect(monkeypatch, tmp_path, specs)
    assert result["ok"] is True
    payload = result["result"]
    assert payload["object_count"] == 2
    by_name = {o["name"]: o for o in payload["objects"]}
    # The object is present but every geometric property is null (not fabricated).
    bad = by_name["BadObj"]
    assert bad["geometry"] is not None
    assert bad["geometry"]["shape_type"] is None
    assert bad["geometry"]["volume"] is None
    assert bad["geometry"]["bounding_box"] is None
    assert bad["inspection_error"] is None
    # The sibling object is unaffected.
    assert by_name["GoodObj"]["geometry"]["volume"] == 42.0


def test_inspect_document_per_object_error_isolation(monkeypatch, tmp_path):
    class _ObjWithBadShape:
        """An object whose ``Shape`` attribute access itself raises."""

        def __init__(self, name):
            self.Name = name
            self.Label = name
            self.TypeId = "Part::Box"
            self.InList = []
            self.OutList = []

        @property
        def Shape(self):
            raise RuntimeError("shape access failed")

    good_shape = _FakeShape(volume=42.0)
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": DOC_ID, "workspace": str(tmp_path)})
    bad = _ObjWithBadShape("BadObj")
    doc.objects["BadObj"] = bad
    good = doc.addObject("Part::Box", "GoodObj")
    good.Name = "GoodObj"
    good.Label = "GoodObj"
    good.Shape = good_shape
    doc.saveAs(str(tmp_path / f"{DOC_ID}.fcstd"))

    result = runner._op_inspect_document(
        {"document_id": DOC_ID, "workspace": str(tmp_path)}
    )
    assert result["ok"] is True
    payload = result["result"]
    assert payload["object_count"] == 2
    by_name = {o["name"]: o for o in payload["objects"]}
    # The failing object reports geometry null + an error, but is not omitted.
    assert by_name["BadObj"]["geometry"] is None
    assert by_name["BadObj"]["inspection_error"] is not None
    assert "shape access failed" in by_name["BadObj"]["inspection_error"]
    # The sibling object is fully reported.
    assert by_name["GoodObj"]["geometry"]["volume"] == 42.0
    assert by_name["GoodObj"]["inspection_error"] is None


def test_inspect_document_multiple_dependency_references(monkeypatch, tmp_path):
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": DOC_ID, "workspace": str(tmp_path)})
    sketch = doc.addObject("Sketcher::SketchObject", "Sketch")
    pad = doc.addObject("PartDesign::Pad", "Pad")
    pocket = doc.addObject("PartDesign::Pocket", "Pocket")
    sketch.InList = [pad, pocket]
    pad.OutList = [sketch]
    pad.InList = [pocket]
    pocket.OutList = [sketch, pad]
    pocket.InList = []
    doc.saveAs(str(tmp_path / f"{DOC_ID}.fcstd"))

    result = runner._op_inspect_document(
        {"document_id": DOC_ID, "workspace": str(tmp_path)}
    )
    assert result["ok"] is True
    by_name = {o["name"]: o for o in result["result"]["objects"]}
    assert set(by_name["Pad"]["depends_on"]) == {"Sketch"}
    assert by_name["Pad"]["depended_on_by"] == ["Pocket"]
    assert set(by_name["Pocket"]["depends_on"]) == {"Sketch", "Pad"}
    assert by_name["Pocket"]["depended_on_by"] == []


def test_inspect_document_deterministic_ordering(monkeypatch, tmp_path):
    specs = [
        {"name": "Zebra", "shape": _FakeShape(volume=1.0)},
        {"name": "Alpha", "shape": _FakeShape(volume=2.0)},
        {"name": "Mid", "shape": _FakeShape(volume=3.0)},
    ]
    first = _inspect(monkeypatch, tmp_path, specs)
    second = _inspect(monkeypatch, tmp_path, specs)
    assert first == second
    names = [o["name"] for o in first["result"]["objects"]]
    assert names == ["Alpha", "Mid", "Zebra"]


def test_inspect_document_angle_conversion_regression(monkeypatch, tmp_path):
    # 90-degree rotation around Y; FreeCAD Rotation.Angle returns radians.
    placement = _FakePlacement(
        _FakeVector(10.0, 20.0, 30.0),
        _FakeRotation(_FakeVector(0.0, 1.0, 0.0), math.pi / 2),
    )
    shape = _FakeShape(volume=5.0)
    specs = [{"name": "RotatedBox", "shape": shape, "placement": placement}]
    result = _inspect(monkeypatch, tmp_path, specs)
    assert result["ok"] is True
    p = result["result"]["objects"][0]["placement"]
    assert p is not None
    assert p["position"] == [10.0, 20.0, 30.0]
    assert p["rotation_axis"] == [0.0, 1.0, 0.0]
    assert p["rotation_angle_deg"] == pytest.approx(90.0)
    assert p["rotation_quaternion"] is None  # _FakeRotation has no .Q


# ---------------------------------------------------------------------------
# MCP tool wrapper (angle regression through the registered tool)
# ---------------------------------------------------------------------------


def _get_inspect_document_tool():
    class _FakeServer:
        def __init__(self):
            self.tools: dict = {}

        def tool(self, name, **kw):
            def deco(fn):
                self.tools[name] = fn
                return fn

            return deco

    server = _FakeServer()
    modeling._register_tools(server, Settings(freecad_timeout_seconds=120))
    return server.tools["freecad_inspect_document"]


def test_inspect_document_tool_angle_conversion(monkeypatch):
    inspect_document_tool = _get_inspect_document_tool()

    bridge = _FakeBridge(
        result={
            "ok": True,
            "op": "inspect_document",
            "result": {
                "document_id": DOC_ID,
                "object_count": 1,
                "root_objects": ["Box1"],
                "objects": [
                    {
                        "name": "Box1",
                        "label": "Box1",
                        "type_id": "Part::Box",
                        "parents": [],
                        "children": [],
                        "group_members": [],
                        "body_membership": None,
                        "depends_on": [],
                        "depended_on_by": [],
                        "geometry": {
                            "shape_type": "Solid",
                            "is_valid": True,
                            "solid_count": 1,
                            "face_count": 6,
                            "edge_count": 12,
                            "vertex_count": 8,
                            "volume": 100.0,
                            "bounding_box": {
                                "xmin": 0.0,
                                "xmax": 10.0,
                                "ymin": 0.0,
                                "ymax": 10.0,
                                "zmin": 0.0,
                                "zmax": 10.0,
                                "x_length": 10.0,
                                "y_length": 10.0,
                                "z_length": 10.0,
                            },
                        },
                        "placement": {
                            "position": [0.0, 0.0, 0.0],
                            "rotation_quaternion": None,
                            "rotation_axis": [0.0, 1.0, 0.0],
                            "rotation_angle_deg": 90.0,
                        },
                        "inspection_error": None,
                    },
                ],
            },
        }
    )

    with patch.object(modeling, "_make_bridge", return_value=bridge):
        result = inspect_document_tool(
            modeling.InspectDocumentParams(document_id=DOC_ID)
        )

    assert result.object_count == 1
    assert result.root_objects == ["Box1"]
    obj = result.objects[0]
    assert obj.name == "Box1"
    assert obj.placement is not None
    assert obj.placement.rotation_angle_deg == 90.0
    assert obj.geometry is not None
    assert obj.geometry.shape_type == "Solid"
    assert bridge.calls[0][0] == "freecad_inspect_document"
    assert bridge.calls[0][1]["document_id"] == DOC_ID
