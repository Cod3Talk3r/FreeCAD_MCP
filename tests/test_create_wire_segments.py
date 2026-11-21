"""Focused unit tests for create_wire segment (line + arc) support.

These tests exercise ``freecad_mcp.freecad_bridge.runner._op_create_wire`` on the
host interpreter by injecting fake FreeCAD and Part modules into sys.modules.
No real FreeCAD is required.
"""

from __future__ import annotations

import math
import sys
import types
from pathlib import Path

import pytest

from freecad_mcp.freecad_bridge import runner
from freecad_mcp.app.direct import validate_direct_request


# ---------------------------------------------------------------------------
# Fake FreeCAD / Part modules
# ---------------------------------------------------------------------------


class _FakeVector:
    def __init__(self, x: float, y: float, z: float) -> None:
        self.x = x
        self.y = y
        self.z = z


class _FakeVertex:
    def __init__(self, x: float, y: float, z: float) -> None:
        self.Point = _FakeVector(x, y, z)


class _FakeEdge:
    def __init__(self, start: _FakeVector, end: _FakeVector) -> None:
        self.start = start
        self.end = end
        self.Vertexes = [_FakeVertex(start.x, start.y, start.z), _FakeVertex(end.x, end.y, end.z)]
        self._is_null = False

    def isNull(self) -> bool:
        return self._is_null


class _FakeWire:
    def __init__(self, edges: list) -> None:
        self.edges = edges
        self.ShapeType = "Wire"
        self._valid = True
        # Bounding box from all edge endpoints.
        xs = [e.start.x for e in edges] + [e.end.x for e in edges]
        ys = [e.start.y for e in edges] + [e.end.y for e in edges]
        zs = [e.start.z for e in edges] + [e.end.z for e in edges]
        self.BoundBox = types.SimpleNamespace(
            XMin=min(xs), XMax=max(xs), YMin=min(ys), YMax=max(ys),
            ZMin=min(zs), ZMax=max(zs),
            XLength=max(xs) - min(xs), YLength=max(ys) - min(ys), ZLength=max(zs) - min(zs),
        )

    def isValid(self) -> bool:
        return self._valid


class _FakePart:
    def __init__(self, fail_on_arc: bool = False, wire_valid: bool = True) -> None:
        self.fail_on_arc = fail_on_arc
        self.wire_valid = wire_valid
        self.make_line_calls: list[tuple] = []
        self.arc_calls: list[tuple] = []
        self.wire_calls: list[list] = []

    def makeLine(self, start: _FakeVector, end: _FakeVector) -> _FakeEdge:
        self.make_line_calls.append((start, end))
        return _FakeEdge(start, end)

    def Arc(self, start: _FakeVector, middle: _FakeVector, end: _FakeVector) -> "_FakeArc":
        self.arc_calls.append((start, middle, end))
        if self.fail_on_arc:
            raise ValueError("degenerate arc")
        return _FakeArc(start, middle, end)

    def Wire(self, edges: list) -> _FakeWire:
        self.wire_calls.append(edges)
        return _FakeWire(edges) if self.wire_valid else _InvalidWire()


class _FakeArc:
    def __init__(self, start: _FakeVector, middle: _FakeVector, end: _FakeVector) -> None:
        self.start = start
        self.middle = middle
        self.end = end

    def toShape(self) -> _FakeEdge:
        return _FakeEdge(self.start, self.end)


class _InvalidWire:
    ShapeType = "Wire"

    def isValid(self) -> bool:
        return False

    @property
    def BoundBox(self):
        raise RuntimeError("no bbox")


class _FakeObj:
    def __init__(self, name: str) -> None:
        self.Name = name
        self.Shape = None


class _FakeDoc:
    def __init__(self) -> None:
        self.objects: dict[str, _FakeObj] = {}
        self.recomputed = False
        self.saved = False

    def getObject(self, name: str) -> _FakeObj | None:
        return self.objects.get(name)

    def addObject(self, type_id: str, name: str) -> _FakeObj:
        obj = _FakeObj(name)
        self.objects[name] = obj
        return obj

    def recompute(self) -> None:
        self.recomputed = True

    def saveAs(self, path: str) -> None:
        self.saved = True
        self.save_path = path
        Path(path).write_bytes(b"fake fcstd content")


class _FakeFreeCAD:
    def __init__(self, doc: _FakeDoc) -> None:
        self.ActiveDocument = doc
        self.Vector = _FakeVector
        self.doc = doc

    def openDocument(self, path: str):
        return self.doc


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _install_fakes(monkeypatch, doc: _FakeDoc, fail_on_arc: bool = False, wire_valid: bool = True) -> _FakePart:
    fc = _FakeFreeCAD(doc)
    part = _FakePart(fail_on_arc=fail_on_arc, wire_valid=wire_valid)
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", part)
    return part


def _workspace(tmp_path: Path) -> str:
    return str(tmp_path)


def _create_fcstd_file(tmp_path: Path, document_id: str) -> None:
    """Create an empty .fcstd file so _open_existing_document succeeds."""
    fcstd_path = tmp_path / f"{document_id}.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_direct_validation_accepts_segment_only_wire() -> None:
    """The direct backend must accept segments without legacy points."""
    validate_direct_request(
        "create_wire",
        {
            "wire_name": "Wire1",
            "points": [],
            "segments": [
                {
                    "type": "arc",
                    "start": {"x": 0, "y": 0, "z": 0},
                    "middle": {"x": 5, "y": 5, "z": 0},
                    "end": {"x": 10, "y": 0, "z": 0},
                }
            ],
        },
    )


def test_op_create_wire_line_only_segments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three connected line segments form a valid wire."""
    doc = _FakeDoc()
    part = _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
            {"type": "line", "start": {"x": 10, "y": 0, "z": 0}, "end": {"x": 10, "y": 10, "z": 0}},
            {"type": "line", "start": {"x": 10, "y": 10, "z": 0}, "end": {"x": 20, "y": 10, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    _create_fcstd_file(tmp_path, "testdoc")
    result = runner._op_create_wire(params)

    assert result["ok"] is True, result.get("error")
    res = result["result"]
    assert res["shape_type"] == "Wire"
    assert res["edge_count"] == 3
    assert res["is_closed"] is False
    assert doc.getObject("Wire1") is not None
    assert len(part.make_line_calls) == 3
    assert len(part.arc_calls) == 0


def test_op_create_wire_line_arc_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line + semicircular arc + line forms a valid wire."""
    doc = _FakeDoc()
    part = _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 0, "y": 0, "z": 0}},
            {"type": "arc", "start": {"x": 0, "y": 0, "z": 0}, "middle": {"x": 0, "y": 5, "z": 0}, "end": {"x": 0, "y": 10, "z": 0}},
            {"type": "line", "start": {"x": 0, "y": 10, "z": 0}, "end": {"x": 0, "y": 20, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    _create_fcstd_file(tmp_path, "testdoc")
    result = runner._op_create_wire(params)

    assert result["ok"] is True, result.get("error")
    res = result["result"]
    assert res["shape_type"] == "Wire"
    assert res["edge_count"] == 3
    assert res["is_closed"] is False
    assert len(part.make_line_calls) == 2
    assert len(part.arc_calls) == 1


def test_op_create_wire_multi_arc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two consecutive arcs form a valid wire."""
    doc = _FakeDoc()
    part = _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "arc", "start": {"x": 0, "y": 0, "z": 0}, "middle": {"x": 5, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
            {"type": "arc", "start": {"x": 10, "y": 0, "z": 0}, "middle": {"x": 15, "y": 0, "z": 0}, "end": {"x": 20, "y": 0, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    _create_fcstd_file(tmp_path, "testdoc")
    result = runner._op_create_wire(params)

    assert result["ok"] is True, result.get("error")
    res = result["result"]
    assert res["shape_type"] == "Wire"
    assert res["edge_count"] == 2
    assert len(part.arc_calls) == 2
    assert len(part.make_line_calls) == 0


def test_op_create_wire_closed_connectivity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Closed wire requires last edge to connect back to first."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
            {"type": "line", "start": {"x": 10, "y": 0, "z": 0}, "end": {"x": 10, "y": 10, "z": 0}},
            {"type": "line", "start": {"x": 10, "y": 10, "z": 0}, "end": {"x": 0, "y": 0, "z": 0}},
        ],
        "closed": True,
        "workspace": _workspace(tmp_path),
    }
    _create_fcstd_file(tmp_path, "testdoc")
    result = runner._op_create_wire(params)

    assert result["ok"] is True, result.get("error")
    assert result["result"]["edge_count"] == 3
    assert result["result"]["is_closed"] is True


def test_op_create_wire_disconnected_edges_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Consecutive edges that do not connect are rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
            {"type": "line", "start": {"x": 99, "y": 0, "z": 0}, "end": {"x": 100, "y": 0, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert result["op"] == "create_wire"
    assert "does not connect" in result["error"]


def test_op_create_wire_closed_not_connecting_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Closed wire where last edge does not connect to first is rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
            {"type": "line", "start": {"x": 10, "y": 0, "z": 0}, "end": {"x": 99, "y": 0, "z": 0}},
        ],
        "closed": True,
        "workspace": _workspace(tmp_path),
    }
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert "closed wire" in result["error"]


def test_op_create_wire_degenerate_arc_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An arc that raises during creation is rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc, fail_on_arc=True)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
            {"type": "arc", "start": {"x": 10, "y": 0, "z": 0}, "middle": {"x": 10, "y": 0, "z": 0}, "end": {"x": 20, "y": 0, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert result["op"] == "create_wire"
    assert "arc" in result["error"]


def test_op_create_wire_invalid_wire_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A wire that reports isValid() == False is rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc, wire_valid=False)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    _create_fcstd_file(tmp_path, "testdoc")
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert result["op"] == "create_wire"
    assert "not valid" in result["error"]


def test_op_create_wire_empty_segments_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty segments list is rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert "non-empty list" in result["error"]


def test_op_create_wire_invalid_segment_type_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A segment with an invalid type is rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "spiral", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert "type must be 'line' or 'arc'" in result["error"]


def test_op_create_wire_arc_missing_middle_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An arc segment without a middle point is rejected."""
    doc = _FakeDoc()
    _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "arc", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 10, "y": 0, "z": 0}},
        ],
        "closed": False,
        "workspace": _workspace(tmp_path),
    }
    result = runner._op_create_wire(params)

    assert result["ok"] is False
    assert "middle is required for arc segments" in result["error"]


def test_op_create_wire_preserves_segment_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Edges are assembled in caller-specified segment order."""
    doc = _FakeDoc()
    part = _install_fakes(monkeypatch, doc)
    params = {
        "document_id": "testdoc",
        "wire_name": "Wire1",
        "segments": [
            {"type": "line", "start": {"x": 0, "y": 0, "z": 0}, "end": {"x": 1, "y": 0, "z": 0}},
            {"type": "line", "start": {"x": 1, "y": 0, "z": 0}, "end": {"x": 1, "y": 1, "z": 0}},
            {"type": "line", "start": {"x": 1, "y": 1, "z": 0}, "end": {"x": 0, "y": 1, "z": 0}},
            {"type": "line", "start": {"x": 0, "y": 1, "z": 0}, "end": {"x": 0, "y": 0, "z": 0}},
        ],
        "closed": True,
        "workspace": _workspace(tmp_path),
    }
    _create_fcstd_file(tmp_path, "testdoc")
    result = runner._op_create_wire(params)

    assert result["ok"] is True, result.get("error")
    # Wire should have been built from all 4 edges in order.
    assert len(part.wire_calls) == 1
    assert len(part.wire_calls[0]) == 4
    assert result["result"]["edge_count"] == 4
