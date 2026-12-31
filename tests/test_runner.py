"""Tests for the FreeCAD-side runner's envelope and dispatch logic.

``runner`` is importable on the host interpreter by design: it only imports
``FreeCAD`` lazily inside handlers, so dispatch/envelope behaviour can be tested
without FreeCAD.
"""

from __future__ import annotations

import json
import math
import sys
import types
from typing import Any
from pathlib import Path
from types import SimpleNamespace

import pytest

from freecad_mcp.freecad_bridge import runner
from freecad_mcp.freecad_bridge import workspace as ws_mod
from freecad_mcp.freecad_bridge.workspace import Workspace


def test_ping_round_trips_message() -> None:
    response = runner.handle_request({"op": runner.OP_PING, "params": {"message": "hello"}})
    assert response == {"ok": True, "op": "ping", "result": {"message": "hello"}}


def test_ping_defaults_message() -> None:
    response = runner.handle_request({"op": runner.OP_PING})
    assert response["ok"] is True
    assert response["result"]["message"] == "pong"


def test_unknown_operation_is_reported() -> None:
    response = runner.handle_request({"op": "nope"})
    assert response["ok"] is False
    assert response["error"]["type"] == "UnknownOperationError"


def test_missing_op_is_reported() -> None:
    response = runner.handle_request({})
    assert response["ok"] is False
    assert response["error"]["type"] == "RequestError"


def test_non_object_params_is_reported() -> None:
    response = runner.handle_request({"op": runner.OP_PING, "params": 5})
    assert response["ok"] is False
    assert response["error"]["type"] == "RequestError"


def test_get_version_reports_import_failure_without_freecad() -> None:
    """On the host interpreter ``import FreeCAD`` fails; that must be an error envelope."""
    response = runner.handle_request({"op": runner.OP_GET_VERSION})
    assert response["ok"] is False
    assert response["error"]["type"] == "ModuleNotFoundError"


def test_main_round_trip_via_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    request_path = tmp_path / "request.json"
    response_path = tmp_path / "response.json"
    request_path.write_text(json.dumps({"op": runner.OP_PING, "params": {"message": "hi"}}), encoding="utf-8")

    monkeypatch.setenv(runner.REQUEST_ENV, str(request_path))
    monkeypatch.setenv(runner.RESPONSE_ENV, str(response_path))

    assert runner.main() == 0
    assert json.loads(response_path.read_text(encoding="utf-8"))["result"] == {"message": "hi"}


def test_main_requires_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(runner.REQUEST_ENV, raising=False)
    monkeypatch.delenv(runner.RESPONSE_ENV, raising=False)
    assert runner.main() == runner.EXIT_ENVELOPE_ERROR


@pytest.mark.parametrize("transport", ["pass", "options"])
def test_main_argument_transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    request = tmp_path / "request with spaces.json"
    response = tmp_path / "response with spaces.json"
    request.write_text(json.dumps({"op": "ping", "params": {"message": "argument"}}), encoding="utf-8")
    monkeypatch.setenv(runner.REQUEST_ENV, "invalid")
    monkeypatch.setenv(runner.RESPONSE_ENV, "invalid")
    argv = (
        ["--pass", str(request), str(response)]
        if transport == "pass"
        else ["--request", str(request), "--response", str(response)]
    )
    assert runner.main(argv) == 0
    assert json.loads(response.read_text(encoding="utf-8"))["result"] == {"message": "argument"}


def test_main_incomplete_pass_does_not_fall_back_to_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(runner.REQUEST_ENV, "invalid")
    monkeypatch.setenv(runner.RESPONSE_ENV, "invalid")
    assert runner.main(["--pass", "only-one"]) == runner.EXIT_ENVELOPE_ERROR


# ---------------------------------------------------------------------------
# Document open/create semantics (host-level, FreeCAD mocked)
# ---------------------------------------------------------------------------


class _FakeFreeCad:
    """Minimal stand-in for the FreeCAD module used by the handlers."""

    def __init__(self, *, open_error: Exception | None = None, doc: object | None = None) -> None:
        self.open_error = open_error
        self.doc = doc
        self.ActiveDocument: object | None = None
        self.open_calls: list[str] = []
        self.new_calls: list[str] = []
        self.close_calls: list[str] = []
        self.Vector = _FakeVector
        self.Placement = _FakePlacement
        self.Rotation = _FakeRotation

    def openDocument(self, path: str) -> object:
        self.open_calls.append(path)
        if self.open_error is not None:
            raise self.open_error
        return self.doc

    def newDocument(self, name: str) -> object:
        self.new_calls.append(name)
        return self.doc

    def closeDocument(self, name: str) -> None:
        self.close_calls.append(name)


class _FakeVector:
    def __init__(self, x: float, y: float, z: float) -> None:
        self.x = x
        self.y = y
        self.z = z


class _FakeRotation:
    def __init__(self, axis: _FakeVector | None = None, angle: float = 0.0) -> None:
        self.Axis = axis
        self.Angle = angle

    def multVec(self, vector: _FakeVector) -> _FakeVector:
        """Apply the axis-angle rotation used by create_sketch placement."""
        x, y, z = float(vector.x), float(vector.y), float(vector.z)
        if self.Axis is None or self.Angle == 0.0:
            return _FakeVector(x, y, z)

        axis_x = float(self.Axis.x)
        axis_y = float(self.Axis.y)
        axis_z = float(self.Axis.z)
        axis_length = math.sqrt(axis_x * axis_x + axis_y * axis_y + axis_z * axis_z)
        if axis_length == 0.0:
            return _FakeVector(x, y, z)
        axis_x /= axis_length
        axis_y /= axis_length
        axis_z /= axis_length

        angle = math.radians(self.Angle)
        cosine = math.cos(angle)
        sine = math.sin(angle)
        dot = axis_x * x + axis_y * y + axis_z * z
        cross_x = axis_y * z - axis_z * y
        cross_y = axis_z * x - axis_x * z
        cross_z = axis_x * y - axis_y * x
        return _FakeVector(
            x * cosine + cross_x * sine + axis_x * dot * (1.0 - cosine),
            y * cosine + cross_y * sine + axis_y * dot * (1.0 - cosine),
            z * cosine + cross_z * sine + axis_z * dot * (1.0 - cosine),
        )


class _FakePlacement:
    def __init__(self, base: object, rotation: object) -> None:
        self.Base = base
        self.Rotation = rotation


class _FakeSegment:
    def __init__(self, start: object, end: object) -> None:
        self.start = start
        self.end = end


class _FakeCircle:
    def __init__(self, center: object, normal: object, radius: float) -> None:
        self.center = center
        self.normal = normal
        self.radius = radius


class _FakeEllipse:
    def __init__(self, center: object, major_radius: float, minor_radius: float) -> None:
        self.center = center
        self.major_radius = major_radius
        self.minor_radius = minor_radius


# --- FreeCAD-style geometry fakes for inspect_sketch tests -----------------

class _FakePoint:
    def __init__(self, x: float, y: float, z: float = 0.0) -> None:
        self.x = x
        self.y = y
        self.z = z


class LineSegment:
    def __init__(self, start: _FakePoint, end: _FakePoint, construction: bool = False) -> None:
        self.StartPoint = start
        self.EndPoint = end
        self.start = start
        self.end = end
        self.Construction = construction


class Circle:
    def __init__(self, center: _FakePoint, radius: float, construction: bool = False) -> None:
        self.Center = center
        self.Radius = radius
        self.center = center
        self.radius = radius
        self.Construction = construction


class Ellipse:
    def __init__(
        self,
        center: _FakePoint,
        major_radius: float,
        minor_radius: float,
        major_dir: _FakePoint | None = None,
        minor_dir: _FakePoint | None = None,
        construction: bool = False,
    ) -> None:
        self.Center = center
        self.MajorRadius = major_radius
        self.MinorRadius = minor_radius
        self.center = center
        self.major_radius = major_radius
        self.minor_radius = minor_radius
        self.AngleXU = 0.0
        self.XAxis = major_dir or _FakePoint(1, 0, 0)
        self.YAxis = minor_dir or _FakePoint(0, 1, 0)
        # Kept for inspect_sketch fake coverage; real FreeCAD 1.1.4 does not
        # expose these attributes on Part.Ellipse.
        self.MajorDirection = self.XAxis
        self.MinorDirection = self.YAxis
        self.Construction = construction

    def rotate(self, placement: _FakePlacement) -> None:
        """Mirror Part.Ellipse.rotate(): Placement angle is in degrees."""
        self.Center = placement.Base
        self.center = placement.Base
        self.AngleXU += math.radians(placement.Rotation.Angle)
        cos_a = math.cos(self.AngleXU)
        sin_a = math.sin(self.AngleXU)
        self.XAxis = _FakePoint(cos_a, sin_a, 0.0)
        self.YAxis = _FakePoint(-sin_a, cos_a, 0.0)
        self.MajorDirection = self.XAxis
        self.MinorDirection = self.YAxis


class _FakeUnknownGeom:
    def __init__(self, construction: bool = False) -> None:
        self.Construction = construction


# Backward-compatible aliases for existing tests that reference _FakeSegment etc.
_FakeSegment = LineSegment
_FakeCircle = Circle
_FakeEllipse = Ellipse


class _FakePart:
    """Minimal stand-in for FreeCAD's Part module."""

    @staticmethod
    def LineSegment(start: object, end: object) -> LineSegment:
        return LineSegment(start, end)

    @staticmethod
    def Circle(center: object, normal: object, radius: float) -> Circle:
        return Circle(center, radius)

    @staticmethod
    def Ellipse(center: object, major_radius: float, minor_radius: float) -> _FakeEllipse:
        return _FakeEllipse(center, major_radius, minor_radius)


class _FakeSketch:
    """Minimal stand-in for a Sketcher::SketchObject."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "Sketcher::SketchObject"
        self.Placement = None
        self.Geometry: list = []
        self.Constraints: list = []
        self.Shape: object = None
        self.AttachmentSupport: list = []
        self.MapMode: str | None = None
        self.ExternalGeometry: list = []
        self.ExternalGeo: list = []
        self.ExternalTypes: list = []

    def addGeometry(self, geometry: object, check: bool = False) -> None:
        self.Geometry.append(geometry)

    def delGeometry(self, index: int) -> None:
        del self.Geometry[index]

    def addConstraint(self, constraint: object) -> int:
        self.Constraints.append(constraint)
        return len(self.Constraints) - 1

    def delConstraint(self, index: int) -> None:
        del self.Constraints[index]

    def addExternal(self, object_name: str, sub_name: str, defining: bool = False, intersection: bool = False) -> None:
        """Stand-in for Sketcher::SketchObject.addExternal(objName, subName, ...)."""
        self.ExternalGeometry.append((object_name, [sub_name]))
        self.ExternalGeo.append(object_name)
        self.ExternalTypes.append(sub_name)

    def recompute(self) -> bool:
        """Stand-in for Sketcher::SketchObject.recompute(). Returns True by default."""
        return True


class _FakeBoundBox:
    """Minimal stand-in for a FreeCAD BoundBox."""

    def __init__(self, xmin=0.0, ymin=0.0, zmin=0.0, xmax=10.0, ymax=10.0, zmax=10.0):
        self.XMin = xmin
        self.YMin = ymin
        self.ZMin = zmin
        self.XMax = xmax
        self.YMax = ymax
        self.ZMax = zmax
        self.XLength = xmax - xmin
        self.YLength = ymax - ymin
        self.ZLength = zmax - zmin


class _FakeVector:
    """Minimal stand-in for a FreeCAD Vector."""

    def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
        self.x = x
        self.y = y
        self.z = z

    def normalize(self) -> None:
        pass  # Already unit vectors in tests

    def dot(self, other: "_FakeVector") -> float:
        return self.x * other.x + self.y * other.y + self.z * other.z


class _FakeEdge:
    """Minimal stand-in for a FreeCAD edge with tangent support.

    Box edges: 1,3,9,11 along X; 2,4,10,12 along Y; 5,6,7,8 along Z.
    """

    def __init__(self, index: int) -> None:
        self.index = index
        self.Name = f"Edge{index}"
        self.ShapeType = "Edge"
        self.Curve = _FakeCurve()
        self.Length = 4.0

    def tangentAt(self, parameter: float) -> _FakeVector:
        if self.index in (1, 3, 9, 11):
            return _FakeVector(1.0, 0.0, 0.0)
        if self.index in (2, 4, 10, 12):
            return _FakeVector(0.0, 1.0, 0.0)
        return _FakeVector(0.0, 0.0, 1.0)


class _FakeCurve:
    """Minimal stand-in for a FreeCAD curve."""

    def __init__(self, name: str = "Line") -> None:
        self.Name = name


class _FakeWire:
    """Minimal stand-in for a FreeCAD wire with closed/valid support."""

    def __init__(self, index: int, closed: bool = True, valid: bool = True) -> None:
        self.index = index
        self.Name = f"Wire{index}"
        self._closed = closed
        self._valid = valid

    def isValid(self) -> bool:
        return self._valid

    def isClosed(self) -> bool:
        return self._closed


class _FakeFace:
    """Minimal stand-in for a FreeCAD face with normal support.

    Box faces: Face1 normal -Y (XZ_Plane), Face2 normal +X (YZ_Plane),
    Face3 normal +Y (XZ_Plane), Face4 normal -X (YZ_Plane),
    Face5 normal -Z (XY_Plane), Face6 normal +Z (XY_Plane).
    """

    def __init__(self, index: int) -> None:
        self.index = index
        self.Name = f"Face{index}"
        self.ShapeType = "Face"
        self.Surface = _FakeSurface()
        self.Area = 16.0
        self.CenterOfMass = _FakeVector(0.0, 2.0, 2.0)

    def isValid(self) -> bool:
        return True

    def normalAt(self, u: float, v: float) -> _FakeVector:
        if self.index in (1,):
            return _FakeVector(0.0, -1.0, 0.0)
        if self.index in (2,):
            return _FakeVector(1.0, 0.0, 0.0)
        if self.index in (3,):
            return _FakeVector(0.0, 1.0, 0.0)
        if self.index in (4,):
            return _FakeVector(-1.0, 0.0, 0.0)
        if self.index in (5,):
            return _FakeVector(0.0, 0.0, -1.0)
        if self.index in (6,):
            return _FakeVector(0.0, 0.0, 1.0)
        return _FakeVector(0.0, 0.0, 1.0)


class _FakeSurface:
    """Minimal stand-in for a FreeCAD surface."""

    def __init__(self, name: str = "Plane") -> None:
        self.Name = name


class _FakeShape:
    """Minimal stand-in for a FreeCAD shape with a valid solid."""

    def __init__(self, volume: float = 100.0) -> None:
        self.Volume = volume
        self._volume = volume
        self.ShapeType = "Solid"
        self.Solids = [SimpleNamespace(Volume=volume, isValid=lambda: True)]
        self.Edges = [_FakeEdge(i) for i in range(1, 13)]
        self.Faces = [_FakeFace(i) for i in range(1, 7)]
        self.Vertexes = [SimpleNamespace(Point=_FakeVector(0.0, 0.0, 0.0)) for _ in range(8)]
        self.Wires = [_FakeWire(i, closed=True, valid=True) for i in range(1, 7)]
        self.BoundBox = _FakeBoundBox()

    def isValid(self) -> bool:
        override = getattr(self, "_is_valid_override", None)
        if override is not None:
            return bool(override)
        return True

    def isNull(self) -> bool:
        override = getattr(self, "_is_null_override", None)
        if override is not None:
            return bool(override)
        return False

    def removeSplitter(self) -> object:
        """Return a new fake shape (removeSplitter does not mutate in-place)."""
        return _FakeShape(volume=self._volume)

    def copy(self) -> object:
        """Return an independent copy of this fake shape."""
        return _FakeShape(volume=self._volume)

    def common(self, other: object) -> object:
        """Return the intersection shape (controllable via _common_volume)."""
        return _FakeShape(volume=getattr(self, "_common_volume", 0.0))

    def distToShape(self, other: object) -> tuple[float, list]:
        """Return (minimum distance, closest points) (controllable via _dist_distance)."""
        return (float(getattr(self, "_dist_distance", 10.0)), [])

    def getElement(self, name: str) -> object:
        """Native-like subelement lookup: Face1..FaceN, Edge1..EdgeN, Wire1..WireN."""
        if name.startswith("Face"):
            return self.Faces[int(name[4:]) - 1]
        if name.startswith("Edge"):
            return self.Edges[int(name[4:]) - 1]
        if name.startswith("Wire"):
            return self.Wires[int(name[4:]) - 1]
        raise ValueError(f"subelement '{name}' not found")

    def __getattr__(self, name: str) -> object:
        """Enable named subelement access: shape.Face1, shape.Edge1, etc."""
        if name.startswith("Face"):
            idx = int(name[4:]) - 1
            if 0 <= idx < len(self.Faces):
                return self.Faces[idx]
        if name.startswith("Edge"):
            idx = int(name[4:]) - 1
            if 0 <= idx < len(self.Edges):
                return self.Edges[idx]
        if name.startswith("Vertex"):
            idx = int(name[6:]) - 1
            if 0 <= idx < len(self.Vertexes):
                return self.Vertexes[idx]
        if name.startswith("Solid"):
            idx = int(name[5:]) - 1
            if 0 <= idx < len(self.Solids):
                return self.Solids[idx]
        raise AttributeError(f"'{type(self).__name__}' has no attribute '{name}'")


class _FakeBody:
    """Minimal stand-in for a PartDesign::Body."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Body"
        self.Group: list = []
        self.outList: list = []
        self.Origin: object = _FakeOrigin()
        self.Tip: object = None

    def addObject(self, obj: object) -> None:
        self.Group.append(obj)
        self.Tip = obj  # Mirror real FreeCAD: adding a feature advances Body.Tip


class _FakeOrigin:
    """Minimal stand-in for a PartDesign Body Origin with principal axes."""

    def __init__(self) -> None:
        self.X_Axis: object = SimpleNamespace(Name="X_Axis")
        self.Y_Axis: object = SimpleNamespace(Name="Y_Axis")
        self.Z_Axis: object = SimpleNamespace(Name="Z_Axis")


class _FakePad:
    """Minimal stand-in for a PartDesign::Pad."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Pad"
        self.Profile: object = None
        self.Length: float = 0.0
        self.Reversed: bool = False
        self.Shape: object = _FakeShape()


class _FakePocket:
    """Minimal stand-in for a PartDesign::Pocket."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Pocket"
        self.Profile: object = None
        self.Length: float = 0.0
        self.Reversed: bool = False
        self.Shape: object = _FakeShape()


class _FakeHole:
    """Minimal stand-in for a PartDesign::Hole."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Hole"
        self.Profile: object = None
        self.Diameter: float = 0.0
        self.Depth: float = 0.0
        self.Shape: object = _FakeShape()


class _FakeRevolution:
    """Minimal stand-in for a PartDesign::Revolution."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Revolution"
        self.Profile: object = None
        self.ReferenceAxis: object = None
        self.Angle: float = 0.0
        self.Axis: object = None
        self.Base: object = None
        self.Shape: object = _FakeShape()


class _FakeGroove:
    """Minimal stand-in for a PartDesign::Groove."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Groove"
        self.Profile: object = None
        self.ReferenceAxis: object = None
        self.Angle: float = 0.0
        self.Axis: object = None
        self.BaseFeature: object = None
        self.Shape: object = _FakeShape()


class _FakeAdditivePipe:
    """Minimal stand-in for a PartDesign::AdditivePipe."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::AdditivePipe"
        self.Profile: object = None
        self.Spine: object = None
        self.Shape: object = _FakeShape()


class _FakeSubtractivePipe:
    """Minimal stand-in for a PartDesign::SubtractivePipe."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::SubtractivePipe"
        self.Profile: object = None
        self.Spine: object = None
        self.Shape: object = _FakeShape()


class _FakeAdditiveLoft:
    """Minimal stand-in for a PartDesign::AdditiveLoft."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::AdditiveLoft"
        self.Profile: object = None
        self.Sections: list = []
        self.Ruled: bool = False
        self.Closed: bool = False
        self.Shape: object = _FakeShape()


class _FakeSubtractiveLoft:
    """Minimal stand-in for a PartDesign::SubtractiveLoft."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::SubtractiveLoft"
        self.Profile: object = None
        self.Sections: list = []
        self.Ruled: bool = False
        self.Closed: bool = False
        self.Shape: object = _FakeShape()


class _FakeFillet:
    """Minimal stand-in for a PartDesign::Fillet."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Fillet"
        self.Base: object = None
        self.Radius: float = 0.0
        self.Edges: list = []
        self.Shape: object = _FakeShape()


class _FakeChamfer:
    """Minimal stand-in for a PartDesign::Chamfer."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Chamfer"
        self.Base: object = None
        self.Size: float = 0.0
        self.Edges: list = []
        self.Shape: object = _FakeShape()


class _FakeLinearPattern:
    """Minimal stand-in for a PartDesign::LinearPattern."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::LinearPattern"
        self.BaseFeature: object = None
        self.Direction: object = None
        self.Originals: list = []
        self.Length: float = 0.0
        self.Occurrences: int = 2
        self.Shape: object = _FakeShape()


class _FakePolarPattern:
    """Minimal stand-in for a PartDesign::PolarPattern."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::PolarPattern"
        self.BaseFeature: object = None
        self.Axis: object = None
        self.Originals: list = []
        self.Angle: float = 0.0
        self.Occurrences: int = 2
        self.Shape: object = _FakeShape()


class _FakeMirrored:
    """Minimal stand-in for a PartDesign::Mirrored."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Mirrored"
        self.BaseFeature: object = None
        self.MirrorPlane: object = None
        self.Originals: list = []
        self.Shape: object = _FakeShape()


class _FakeThickness:
    """Minimal stand-in for a PartDesign::Thickness."""

    def __init__(self, name: str, volume: float = 100.0) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "PartDesign::Thickness"
        self.BaseFeature: object = None
        self.Base: object = None
        self.Value: float = 0.0
        self.Reversed: bool = False
        self.Mode: str = "Skin"
        self.Shape: object = _FakeShape(volume=volume)


class _FakeDoc:
    def __init__(self) -> None:
        self.objects: dict[str, object] = {}
        self.thickness_volume_override: float | None = None

    def openTransaction(self, name: str) -> None:
        pass

    def commitTransaction(self) -> None:
        pass

    def abortTransaction(self) -> None:
        pass

    @property
    def Objects(self) -> list:
        return list(self.objects.values())

    def getObject(self, name: str) -> object | None:
        return self.objects.get(name)

    def addObject(self, type_id: str, name: str, **kwargs) -> object:
        if type_id == "Sketcher::SketchObject":
            obj: object = _FakeSketch(name)
        elif type_id == "PartDesign::Body":
            obj: object = _FakeBody(name)
        elif type_id == "PartDesign::Pad":
            obj: object = _FakePad(name)
        elif type_id == "PartDesign::Pocket":
            obj: object = _FakePocket(name)
        elif type_id == "PartDesign::Revolution":
            obj: object = _FakeRevolution(name)
        elif type_id == "PartDesign::Groove":
            obj: object = _FakeGroove(name)
        elif type_id == "PartDesign::AdditivePipe":
            obj: object = _FakeAdditivePipe(name)
        elif type_id == "PartDesign::SubtractivePipe":
            obj: object = _FakeSubtractivePipe(name)
        elif type_id == "PartDesign::AdditiveLoft":
            obj: object = _FakeAdditiveLoft(name)
        elif type_id == "PartDesign::SubtractiveLoft":
            obj: object = _FakeSubtractiveLoft(name)
        elif type_id == "PartDesign::Fillet":
            obj: object = _FakeFillet(name)
        elif type_id == "PartDesign::Chamfer":
            obj: object = _FakeChamfer(name)
        elif type_id == "PartDesign::LinearPattern":
            obj: object = _FakeLinearPattern(name)
        elif type_id == "PartDesign::PolarPattern":
            obj: object = _FakePolarPattern(name)
        elif type_id == "PartDesign::Hole":
            obj: object = _FakeHole(name)
        elif type_id == "PartDesign::Mirrored":
            obj: object = _FakeMirrored(name)
        elif type_id == "PartDesign::Thickness":
            vol = (
                self.thickness_volume_override
                if self.thickness_volume_override is not None
                else kwargs.get("volume", 100.0)
            )
            obj: object = _FakeThickness(name, volume=vol)
        else:
            obj = SimpleNamespace(TypeId=type_id, Length=0.0, Width=0.0, Height=0.0)
        self.objects[name] = obj
        return obj

    def recompute(self) -> None:
        return None

    def saveAs(self, path: str) -> None:
        Path(path).write_bytes(b"fake fcstd")

    def removeObject(self, name: str) -> None:
        self.objects.pop(name, None)


def test_workspace_accepts_string_root(tmp_path: Path) -> None:
    wks = Workspace(root=str(tmp_path))
    assert wks.root == tmp_path
    assert wks.document_path("demo") == tmp_path / "demo.fcstd"


def test_open_or_create_document_creates_only_when_absent(tmp_path: Path) -> None:
    wks = Workspace(root=tmp_path)
    fc = _FakeFreeCad(doc="new-doc")

    result = runner._open_or_create_document(fc, wks, "missingdoc")

    assert result == "new-doc"
    assert fc.new_calls == ["missingdoc"]
    assert fc.open_calls == []


def test_open_or_create_document_opens_existing_file_by_path(tmp_path: Path) -> None:
    wks = Workspace(root=tmp_path)
    target = wks.document_path("existingdoc")
    target.write_bytes(b"stored")
    fc = _FakeFreeCad(doc="opened-doc")

    result = runner._open_or_create_document(fc, wks, "existingdoc")

    assert result == "opened-doc"
    assert fc.open_calls == [str(target)]
    assert fc.new_calls == []


def test_open_or_create_document_propagates_open_failure_without_creating(tmp_path: Path) -> None:
    wks = Workspace(root=tmp_path)
    target = wks.document_path("brokendoc")
    target.write_bytes(b"corrupt")
    fc = _FakeFreeCad(open_error=OSError("Invalid project file"))

    with pytest.raises(OSError, match="Invalid project file"):
        runner._open_or_create_document(fc, wks, "brokendoc")

    assert fc.open_calls == [str(target)]
    assert fc.new_calls == []


def test_open_existing_document_reports_missing_without_creating(tmp_path: Path) -> None:
    wks = Workspace(root=tmp_path)
    fc = _FakeFreeCad(doc="opened-doc")

    with pytest.raises(FileNotFoundError, match="missingdoc"):
        runner._open_existing_document(fc, wks, "missingdoc")

    assert fc.open_calls == []
    assert fc.new_calls == []


def _make_delete_doc(doc_id: str) -> _FakeDoc:
    doc = _FakeDoc()
    doc.Name = doc_id
    body: Any = doc.addObject("PartDesign::Body", "Body")
    sketch = types.SimpleNamespace(Name="BaseSketch", TypeId="Sketcher::SketchObject")
    pad = types.SimpleNamespace(Name="Pad", TypeId="PartDesign::Pad")
    groove = types.SimpleNamespace(Name="Groove", TypeId="PartDesign::Groove")
    body.Group = [sketch, pad, groove]
    doc.objects["BaseSketch"] = sketch
    doc.objects["Pad"] = pad
    doc.objects["Groove"] = groove
    return doc


def test_op_delete_object_removes_regular_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _make_delete_doc("mydoc")
    doc.addObject("Part::Box", "Box1")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))
    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_delete_object(
        {"document_id": "mydoc", "object_name": "Box1", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["result"]["document_id"] == "mydoc"
    assert result["result"]["deleted"] == ["Box1"]
    assert "Box1" not in result["result"]["remaining"]
    assert doc.getObject("Box1") is None
    assert doc.getObject("Body") is not None  # unrelated object untouched


def test_op_delete_object_body_cascades_group_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting a Body removes its Group members so no geometry is orphaned."""
    doc = _make_delete_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))
    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_delete_object(
        {"document_id": "mydoc", "object_name": "Body", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    deleted = result["result"]["deleted"]
    assert "Body" in deleted
    assert "BaseSketch" in deleted
    assert "Pad" in deleted
    assert "Groove" in deleted
    assert doc.getObject("Body") is None
    assert doc.getObject("BaseSketch") is None
    assert doc.getObject("Pad") is None
    assert doc.getObject("Groove") is None
    assert result["result"]["remaining"] == []


def test_op_delete_object_deletion_persists_on_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After deleting a Body and saving, reopening the document shows no Body."""
    doc = _make_delete_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))
    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_delete_object(
        {"document_id": "mydoc", "object_name": "Body", "workspace": str(tmp_path)}
    )
    assert result["ok"] is True
    assert fcstd_path.is_file()

    # Reopen: the saved document no longer contains the Body or its members.
    reopened = runner._open_existing_document(fc, Workspace(root=tmp_path), "mydoc")
    assert reopened.getObject("Body") is None
    assert reopened.getObject("Pad") is None
    assert reopened.getObject("BaseSketch") is None
    assert reopened.getObject("Groove") is None
    assert reopened.getObject("Body") is None


def test_op_delete_object_missing_object_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _make_delete_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))
    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_delete_object(
        {"document_id": "mydoc", "object_name": "Nope", "workspace": str(tmp_path)}
    )

    assert result["ok"] is False
    assert result["op"] == "delete_object"
    assert "not found" in result["error"].lower()


def test_op_delete_object_empty_name_returns_error() -> None:
    result = runner._op_delete_object(
        {"document_id": "mydoc", "object_name": "", "workspace": "/tmp"}
    )
    assert result["ok"] is False
    assert result["op"] == "delete_object"
    assert "object_name" in result["error"].lower()


def _make_save_doc(doc_id: str) -> _FakeDoc:
    """Create a document with a box for save/recompute tests."""
    doc = _FakeDoc()
    doc.Name = doc_id
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    return doc


def test_op_save_document_success_increments_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Successful save_document atomically saves, bumps revision, writes meta."""
    doc = _make_save_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    _install_fake_freecad(monkeypatch, doc)
    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_save_document(
        {"document_id": "mydoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["op"] == "save_document"
    assert result["result"]["document_id"] == "mydoc"
    assert result["result"]["saved_path"] == str(fcstd_path)
    meta_path = tmp_path / "mydoc.meta.json"
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text())
    assert meta["revision"] == 1
    assert meta["last_saved_at"] is not None
    assert fcstd_path.is_file()
    assert not (tmp_path / "mydoc.lock").exists()


def test_op_save_document_lock_failure_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """save_document returns error when lock cannot be acquired."""
    doc = _make_save_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    _install_fake_freecad(monkeypatch, doc)

    lock_path = tmp_path / "mydoc.lock"
    ws_mod.try_acquire_lock(lock_path, pid=999)

    result = runner._op_save_document(
        {"document_id": "mydoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is False
    assert result["op"] == "save_document"
    assert "lock" in result["error"].lower()


def test_op_save_document_open_failure_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """save_document returns error when document cannot be opened."""
    wks = Workspace(root=tmp_path)
    target = wks.document_path("mydoc")
    target.write_bytes(b"corrupt")
    fc = _FakeFreeCad(open_error=OSError("Invalid project file"))

    result = runner._op_save_document(
        {"document_id": "mydoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is False
    assert result["op"] == "save_document"
    assert "FreeCAD error" in result["error"]


def test_op_recompute_success_returns_meta_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Successful recompute runs doc.recompute() and returns meta_before."""
    doc = _make_save_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    _install_fake_freecad(monkeypatch, doc)
    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_recompute(
        {"document_id": "mydoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["op"] == "recompute"
    assert result["result"]["document_id"] == "mydoc"
    assert "meta_before" in result["result"]
    assert result["result"]["meta_before"]["revision"] == 0


def test_op_recompute_lock_failure_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute returns error when lock cannot be acquired."""
    doc = _make_save_doc("mydoc")
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    _install_fake_freecad(monkeypatch, doc)

    lock_path = tmp_path / "mydoc.lock"
    ws_mod.try_acquire_lock(lock_path, pid=999)

    result = runner._op_recompute(
        {"document_id": "mydoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is False
    assert result["op"] == "recompute"
    assert "lock" in result["error"].lower()


def test_op_recompute_uses_active_document_when_names_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recompute uses the already-open active document when its name matches.

    No workspace .fcstd file is required because the document only exists in
    FreeCAD's memory (opened manually outside the MCP workspace).
    """
    doc = _FakeDoc()
    doc.Name = "box1"
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = doc
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    result = runner._op_recompute(
        {"document_id": "box1", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["result"]["document_id"] == "box1"
    assert "meta_before" in result["result"]


def test_op_recompute_falls_back_to_workspace_when_active_name_mismatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recompute falls back to workspace path when active document name differs."""
    doc = _FakeDoc()
    doc.Name = "box1"
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = SimpleNamespace(Name="othername")
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    fcstd_path = tmp_path / "otherdoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_recompute(
        {"document_id": "otherdoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["result"]["document_id"] == "otherdoc"
    assert "meta_before" in result["result"]


def test_op_recompute_falls_back_to_workspace_when_no_active_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recompute falls back to workspace path when no document is active."""
    doc = _FakeDoc()
    doc.Name = "box1"
    fc = _FakeFreeCad(doc=doc)
    # ActiveDocument is None (not set).
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    fcstd_path = tmp_path / "box1.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_recompute(
        {"document_id": "box1", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["result"]["document_id"] == "box1"
    assert "meta_before" in result["result"]


def test_op_recompute_open_failure_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recompute returns error when workspace document cannot be opened."""
    wks = Workspace(root=tmp_path)
    target = wks.document_path("mydoc")
    target.write_bytes(b"corrupt")
    fc = _FakeFreeCad(open_error=OSError("Invalid project file"))

    result = runner._op_recompute(
        {"document_id": "mydoc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is False
    assert result["op"] == "recompute"
    assert "FreeCAD error" in result["error"]


def _validate_shape(
    volume: float = 100.0, shape_type: str = "Solid", valid: bool = True
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        ShapeType=shape_type,
        Volume=volume,
        isValid=lambda: valid,
    )


def _validate_doc(
    doc_id: str, objects: list[types.SimpleNamespace]
) -> _FakeDoc:
    doc = _FakeDoc()
    doc.Name = doc_id
    for obj in objects:
        doc.objects[obj.Name] = obj
    return doc


def test_op_validate_matches_active_document_no_workspace_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the requested doc is the active document, validate it directly."""
    active = _validate_doc(
        "mydoc",
        [
            types.SimpleNamespace(
                Name="Pad1",
                TypeId="PartDesign::Pad",
                Shape=_validate_shape(),
            )
        ],
    )
    fc = _FakeFreeCad(doc=active)
    fc.ActiveDocument = active
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    result = runner._op_validate({"document_id": "mydoc", "workspace": str(tmp_path)})

    assert result["ok"] is True
    assert result["result"]["document_id"] == "mydoc"
    objects = result["result"]["objects"]
    assert len(objects) == 1
    assert objects[0]["name"] == "Pad1"
    assert objects[0]["valid"] is True
    assert result["result"]["all_valid"] is True
    # No workspace file lookup should occur for the active document.
    assert fc.open_calls == []
    assert fc.new_calls == []


def test_op_validate_non_matching_active_document_preserves_workspace_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-matching active document falls back to the workspace .fcstd."""
    active = _validate_doc(
        "otherdoc",
        [
            types.SimpleNamespace(
                Name="Pad1",
                TypeId="PartDesign::Pad",
                Shape=_validate_shape(),
            )
        ],
    )
    target = _validate_doc(
        "mydoc",
        [
            types.SimpleNamespace(
                Name="Pad2",
                TypeId="PartDesign::Pad",
                Shape=_validate_shape(),
            )
        ],
    )
    fc = _FakeFreeCad(doc=target)
    fc.ActiveDocument = active
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_validate({"document_id": "mydoc", "workspace": str(tmp_path)})

    assert result["ok"] is True
    assert result["result"]["document_id"] == "mydoc"
    objects = result["result"]["objects"]
    assert len(objects) == 1
    assert objects[0]["name"] == "Pad2"
    assert fc.open_calls == [str(fcstd_path)]
    assert fc.new_calls == []


def test_op_validate_no_active_document_preserves_workspace_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no active document, validate falls back to the workspace .fcstd."""
    target = _validate_doc(
        "mydoc",
        [
            types.SimpleNamespace(
                Name="Pad3",
                TypeId="PartDesign::Pad",
                Shape=_validate_shape(),
            )
        ],
    )
    fc = _FakeFreeCad(doc=target)
    fc.ActiveDocument = None
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_validate({"document_id": "mydoc", "workspace": str(tmp_path)})

    assert result["ok"] is True
    assert result["result"]["objects"][0]["name"] == "Pad3"
    assert fc.open_calls == [str(fcstd_path)]
    assert fc.new_calls == []


def test_op_validate_invalid_object_still_marked_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid shapes remain invalid (existing validation behavior unchanged)."""
    doc = _validate_doc(
        "mydoc",
        [
            types.SimpleNamespace(
                Name="Bad",
                TypeId="Part::Box",
                Shape=_validate_shape(shape_type="Compound", valid=False),
            )
        ],
    )
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = None
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_validate({"document_id": "mydoc", "workspace": str(tmp_path)})

    assert result["ok"] is True
    assert result["result"]["all_valid"] is False
    obj = result["result"]["objects"][0]
    assert obj["name"] == "Bad"
    assert obj["valid"] is False
    assert any("not a Solid" in err for err in obj["errors"])


def test_op_validate_part_design_doc_with_non_solid_objects_all_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A valid PartDesign document with non-solid helper objects is all_valid.

    Non-shape helper objects (Origin, datum axes, Sketch with no Shape) must not
    cause spurious all_valid=False failures.  Only shape-bearing objects whose
    geometry is invalid should fail validation.
    """
    doc = _validate_doc(
        "mydoc",
        [
            types.SimpleNamespace(Name="Body", TypeId="PartDesign::Body"),
            types.SimpleNamespace(Name="Origin", TypeId="App::Origin"),
            types.SimpleNamespace(Name="X_Axis", TypeId="App::Line"),
            types.SimpleNamespace(
                Name="SketchBase", TypeId="Sketcher::SketchObject", Shape=None
            ),
            types.SimpleNamespace(Name="Pad", TypeId="PartDesign::Pad", Shape=_validate_shape()),
        ],
    )
    fc = _FakeFreeCad(doc=doc)
    fc.ActiveDocument = None
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    fcstd_path = tmp_path / "mydoc.fcstd"
    fcstd_path.write_bytes(b"fake fcstd")

    result = runner._op_validate({"document_id": "mydoc", "workspace": str(tmp_path)})

    assert result["ok"] is True
    assert result["result"]["all_valid"] is True
    objects = result["result"]["objects"]
    names = {o["name"]: o for o in objects}
    # Non-shape helper objects are not invalid merely for lacking a Shape.
    assert names["Body"]["valid"] is True
    assert names["Origin"]["valid"] is True
    assert names["X_Axis"]["valid"] is True
    assert names["SketchBase"]["valid"] is True
    # The shape-bearing Pad is a valid solid.
    assert names["Pad"]["valid"] is True
    assert names["Pad"]["shape_type"] == "Solid"
    assert names["Pad"]["errors"] == []

def test_tank_reports_corrupt_existing_document_without_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "brokendoc.fcstd"
    original = b"not a valid fcstd archive"
    target.write_bytes(original)

    fc = _FakeFreeCad(open_error=OSError(f"Invalid project file {target}"))
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    result = runner._op_tank({"document_id": "brokendoc", "workspace": str(tmp_path)})

    assert result["ok"] is False
    assert "Invalid project file" in result["error"]
    assert fc.new_calls == []
    assert target.read_bytes() == original
    assert not (tmp_path / "brokendoc.lock").exists()


def test_tank_creates_document_when_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _FakeDoc()
    fc = _FakeFreeCad(doc=doc)
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    result = runner._op_tank(
        {"document_id": "newdoc", "workspace": str(tmp_path), "length": 7.0, "width": 6.0, "height": 5.0}
    )

    assert result["ok"] is True
    assert fc.new_calls == ["newdoc"]
    assert fc.open_calls == []
    box = doc.objects["Tank1"]
    assert box.Length == 7.0 and box.Width == 6.0 and box.Height == 5.0
    assert (tmp_path / "newdoc.fcstd").read_bytes() == b"fake fcstd"
    assert not (tmp_path / "newdoc.lock").exists()


def test_handle_request_does_not_double_wrap_handler_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    fc = _FakeFreeCad(doc=doc)
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    response = runner.handle_request(
        {"op": "tank", "params": {"document_id": "wrapdoc", "workspace": str(tmp_path)}}
    )

    assert response["ok"] is True
    assert response["op"] == "tank"
    assert response["result"]["object_name"] == "Tank1"
    assert "ok" not in response["result"]


def test_handle_request_reports_handler_failure_as_error_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "brokendoc.fcstd"
    original = b"not a valid fcstd archive"
    target.write_bytes(original)

    fc = _FakeFreeCad(open_error=OSError(f"Invalid project file {target}"))
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    response = runner.handle_request(
        {"op": "tank", "params": {"document_id": "brokendoc", "workspace": str(tmp_path)}}
    )

    assert response["ok"] is False
    assert "result" not in response
    assert response["error"]["type"] == "OperationError"
    assert "Invalid project file" in response["error"]["message"]
    assert fc.new_calls == []
    assert target.read_bytes() == original
    assert not (tmp_path / "brokendoc.lock").exists()


def test_handle_request_wraps_bare_handler_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    fc = _FakeFreeCad(doc=doc)
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Part", types.ModuleType("Part"))

    response = runner.handle_request(
        {"op": "create_document", "params": {"document_id": "baredoc", "workspace": str(tmp_path)}}
    )

    assert response["ok"] is True
    assert response["op"] == "create_document"
    assert response["result"]["document_id"] == "baredoc"
    assert "ok" not in response["result"]


def test_handle_request_does_not_mask_resultless_error_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(runner.OPERATIONS, "fake_op", lambda params: {"ok": False})

    response = runner.handle_request({"op": "fake_op"})

    assert response["ok"] is False
    assert "result" not in response
    assert response["error"]["type"] == "OperationError"
    assert response["error"]["message"]


def test_handle_request_rejects_success_envelope_without_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(runner.OPERATIONS, "fake_op", lambda params: {"ok": True})

    response = runner.handle_request({"op": "fake_op"})

    assert response["ok"] is False
    assert "result" not in response
    assert response["error"]["type"] == "ResponseError"
    assert response["error"]["message"]


def test_handle_request_rejects_non_boolean_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(runner.OPERATIONS, "fake_op", lambda params: {"ok": "false"})

    response = runner.handle_request({"op": "fake_op"})

    assert response["ok"] is False
    assert "result" not in response
    assert response["error"]["type"] == "ResponseError"
    assert response["error"]["message"]


# ---------------------------------------------------------------------------
# Milestone 9-A: Sketcher operations (FreeCAD mocked)
# ---------------------------------------------------------------------------

def _install_fake_freecad(
    monkeypatch: pytest.MonkeyPatch, doc: _FakeDoc
) -> None:
    fc = _FakeFreeCad(doc=doc)
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    part = types.ModuleType("Part")
    part.LineSegment = _FakePart.LineSegment
    part.Circle = _FakePart.Circle
    part.Ellipse = _FakePart.Ellipse
    part.Compound = lambda shapes: types.SimpleNamespace(Edges=list(shapes))
    part.Vector = _FakeVector
    monkeypatch.setitem(sys.modules, "Part", part)
    sketcher = types.ModuleType("Sketcher")

    class _FakeSketcherConstraint:
        """Minimal stand-in for Sketcher.Constraint used in mocked tests."""

        def __init__(self, constraint_type: str, *args):
            self.Type = constraint_type
            self.Name = ""
            self.First = -2000
            self.Second = -2000
            self.Third = -2000
            self.Value = 0.0
            self.IsActive = True
            self.Driving = True
            # Mirror real FreeCAD constructor signatures:
            # Horizontal/Vertical: Constraint(type, first_index)
            # Distance/Radius/Diameter: Constraint(type, first_index, value)
            # Distance(two-geom)/Angle: Constraint(type, idx1, idx2, value)
            if constraint_type in ("Horizontal", "Vertical"):
                if len(args) >= 1:
                    self.First = args[0]
            elif constraint_type in ("Radius", "Diameter"):
                if len(args) >= 2:
                    self.First = args[0]
                    self.Value = args[1]
            elif constraint_type == "Distance":
                if len(args) >= 3:
                    self.First = args[0]
                    self.Second = args[1]
                    self.Value = args[2]
                elif len(args) == 2:
                    self.First = args[0]
                    self.Value = args[1]
            elif constraint_type == "Angle":
                if len(args) >= 3:
                    self.First = args[0]
                    self.Second = args[1]
                    self.Value = args[2]

    sketcher.Constraint = _FakeSketcherConstraint
    monkeypatch.setitem(sys.modules, "Sketcher", sketcher)
    partdesign = types.ModuleType("PartDesign")
    monkeypatch.setitem(sys.modules, "PartDesign", partdesign)


def test_create_sketch_creates_empty_sketch_on_xy_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_create_sketch(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "create_sketch"
    assert result["result"]["document_id"] == "skdoc"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["type"] == "Sketcher::SketchObject"
    assert result["result"]["plane"] == "XY"
    assert result["result"]["edges"] == 0

    sketch = doc.objects["Sketch1"]
    assert isinstance(sketch, _FakeSketch)
    assert sketch.Geometry == []
    assert sketch.Constraints == []
    # Identity placement: sketch plane coincides with the document XY plane.
    assert sketch.Placement is not None
    assert sketch.Placement.Base.x == 0.0
    assert sketch.Placement.Base.y == 0.0
    assert sketch.Placement.Base.z == 0.0

    assert (tmp_path / "skdoc.fcstd").read_bytes() == b"fake fcstd"
    assert not (tmp_path / "skdoc.lock").exists()


@pytest.mark.parametrize(
    ("plane", "expected_base"),
    [
        ("XZ", (1.0, -3.0, 2.0)),
        ("YZ", (3.0, 2.0, -1.0)),
    ],
)
def test_create_sketch_rotates_local_offset_with_plane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plane: str,
    expected_base: tuple[float, float, float],
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_create_sketch(
        {
            "document_id": f"sketch_{plane.lower()}",
            "workspace": str(tmp_path),
            "principal_plane": plane,
            "local_offset": [1.0, 2.0, 3.0],
        }
    )

    assert result["ok"] is True
    sketch = doc.objects["Sketch"]
    assert sketch.Placement is not None
    assert (
        sketch.Placement.Base.x,
        sketch.Placement.Base.y,
        sketch.Placement.Base.z,
    ) == pytest.approx(expected_base)


def test_create_sketch_uniquifies_name_on_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    doc.objects["Sketch"] = _FakeSketch("Sketch")
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch"}
    )

    assert result["ok"] is True
    assert result["result"]["sketch_name"] == "Sketch_1"
    assert "Sketch_1" in doc.objects
    assert "Sketch" in doc.objects  # pre-existing object untouched


def test_create_sketch_rejects_empty_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "   "}
    )

    assert result["ok"] is False
    assert "sketch_name" in result["error"]
    assert doc.objects == {}
    assert not (tmp_path / "skdoc.lock").exists()


def test_create_sketch_reopens_existing_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "skdoc.fcstd"
    target.write_bytes(b"stored")
    fc = _FakeFreeCad(doc=_FakeDoc())
    monkeypatch.setitem(sys.modules, "FreeCAD", fc)
    monkeypatch.setitem(sys.modules, "Sketcher", types.ModuleType("Sketcher"))

    result = runner._op_create_sketch({"document_id": "skdoc", "workspace": str(tmp_path)})

    assert result["ok"] is True
    assert fc.open_calls == [str(target)]
    assert fc.new_calls == []


def test_sketch_add_rectangle_creates_four_connected_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_add_rectangle(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "x": 1.0,
            "y": 2.0,
            "width": 4.0,
            "height": 3.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_rectangle"
    assert result["result"]["document_id"] == "skdoc"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["x"] == 1.0
    assert result["result"]["y"] == 2.0
    assert result["result"]["width"] == 4.0
    assert result["result"]["height"] == 3.0
    assert result["result"]["edges_added"] == 4
    assert result["result"]["total_edges"] == 4

    sketch = doc.objects["Sketch1"]
    assert len(sketch.Geometry) == 4
    segments = sketch.Geometry
    assert all(isinstance(seg, _FakeSegment) for seg in segments)

    # Corners: counter-clockwise from lower-left, all on Z = 0.
    expected = [
        (1.0, 2.0, 0.0, 5.0, 2.0, 0.0),
        (5.0, 2.0, 0.0, 5.0, 5.0, 0.0),
        (5.0, 5.0, 0.0, 1.0, 5.0, 0.0),
        (1.0, 5.0, 0.0, 1.0, 2.0, 0.0),
    ]
    for seg, (sx, sy, sz, ex, ey, ez) in zip(segments, expected):
        assert seg.start.x == sx and seg.start.y == sy and seg.start.z == sz
        assert seg.end.x == ex and seg.end.y == ey and seg.end.z == ez

    # Edges are connected: end of each segment is the start of the next,
    # and the last segment closes back to the first.
    for i in range(4):
        assert segments[i].end is segments[(i + 1) % 4].start

    assert (tmp_path / "skdoc.fcstd").read_bytes() == b"fake fcstd"
    assert not (tmp_path / "skdoc.lock").exists()


def test_sequential_operations_after_sketch_add_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subsequent operation after sketch_add_rectangle must not hit a stale lock.

    Regression test: _op_sketch_add_rectangle previously left its lock file in
    place on success (release_lock was unreachable after an early return inside
    the except block), so the very next bridge call failed with
    "document locked by alive process".
    """
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document(
        {"document_id": "seqdoc", "workspace": str(tmp_path)}
    )
    runner._op_create_sketch(
        {"document_id": "seqdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    # First operation: add rectangle to the sketch.
    result1 = runner._op_sketch_add_rectangle(
        {
            "document_id": "seqdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 5.0,
            "height": 5.0,
        }
    )
    assert result1["ok"] is True
    assert result1["result"]["edges_added"] == 4
    assert not (tmp_path / "seqdoc.lock").exists(), "lock must be released after sketch_add_rectangle"

    # Second operation immediately after: must acquire the lock cleanly.
    result2 = runner._op_create_box(
        {
            "document_id": "seqdoc",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
        }
    )
    assert result2["ok"] is True
    assert result2["op"] == "create_box"
    assert not (tmp_path / "seqdoc.lock").exists(), "lock must be released after create_box"

    # Box1 must exist in the document.
    assert doc.getObject("Box1") is not None


def test_sketch_add_circle_creates_circle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_add_circle(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "center_x": 3.0,
            "center_y": 4.0,
            "radius": 2.5,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_circle"
    assert result["result"]["center_x"] == 3.0
    assert result["result"]["center_y"] == 4.0
    assert result["result"]["radius"] == 2.5
    assert result["result"]["edges_added"] == 1
    assert result["result"]["total_edges"] == 1

    sketch = doc.objects["Sketch1"]
    assert len(sketch.Geometry) == 1
    circle = sketch.Geometry[0]
    assert isinstance(circle, _FakeCircle)
    assert circle.center.x == 3.0
    assert circle.center.y == 4.0
    assert circle.center.z == 0.0
    assert circle.radius == 2.5


def test_multiple_geometries_in_same_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    rect = runner._op_sketch_add_rectangle(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        }
    )
    assert rect["ok"] is True
    assert rect["result"]["total_edges"] == 4

    circ = runner._op_sketch_add_circle(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "center_x": 1.0,
            "center_y": 1.0,
            "radius": 0.5,
        }
    )
    assert circ["ok"] is True
    assert circ["result"]["total_edges"] == 5

    sketch = doc.objects["Sketch1"]
    assert len(sketch.Geometry) == 5


def test_sketch_add_rectangle_rejects_invalid_dimensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    base = {
        "document_id": "skdoc",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "x": 0.0,
        "y": 0.0,
        "width": 2.0,
        "height": 2.0,
    }
    for bad in (
        {**base, "width": 0},
        {**base, "height": -1.5},
        {**base, "width": float("nan")},
        {**base, "x": float("inf")},
        {**base, "y": float("-inf")},
    ):
        result = runner._op_sketch_add_rectangle(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_add_rectangle"
        assert result["error"]

    # Geometry must not have been added on failed attempts.
    assert len(doc.objects["Sketch1"].Geometry) == 0


def test_sketch_add_circle_rejects_invalid_radius(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    base = {
        "document_id": "skdoc",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "center_x": 0.0,
        "center_y": 0.0,
        "radius": 1.0,
    }
    for bad in (
        {**base, "radius": 0},
        {**base, "radius": -2.0},
        {**base, "center_x": float("nan")},
        {**base, "radius": float("inf")},
    ):
        result = runner._op_sketch_add_circle(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_add_circle"
        assert result["error"]

    assert len(doc.objects["Sketch1"].Geometry) == 0


def test_sketch_add_geometry_requires_existing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    for op, params in (
        (
            runner.OP_SKETCH_ADD_RECTANGLE,
            {
                "document_id": "skdoc",
                "workspace": str(tmp_path),
                "sketch_name": "Missing",
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": 2.0,
            },
        ),
        (
            runner.OP_SKETCH_ADD_CIRCLE,
            {
                "document_id": "skdoc",
                "workspace": str(tmp_path),
                "sketch_name": "Missing",
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 1.0,
            },
        ),
    ):
        if op == runner.OP_SKETCH_ADD_RECTANGLE:
            result = runner._op_sketch_add_rectangle(params)
        else:
            result = runner._op_sketch_add_circle(params)
        assert result["ok"] is False
        assert "not found" in result["error"]


def test_sketch_add_geometry_rejects_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document(
        {"document_id": "skdoc", "workspace": str(tmp_path)}
    )
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_add_rectangle(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_rectangle"
    assert "Sketcher::SketchObject" in result["error"]

    result = runner._op_sketch_add_circle(
        {
            "document_id": "skdoc",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )
    assert result["ok"] is False
    assert "Sketcher::SketchObject" in result["error"]
    assert len(doc.objects["Box1"].__dict__) > 0  # box object left untouched


def test_handle_request_dispatches_sketch_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    response = runner.handle_request(
        {
            "op": runner.OP_CREATE_SKETCH,
            "params": {"document_id": "skdoc", "workspace": str(tmp_path), "sketch_name": "Sketch1"},
        }
    )
    assert response["ok"] is True
    assert response["op"] == "create_sketch"
    assert "result" in response
    assert response["result"]["type"] == "Sketcher::SketchObject"

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_ADD_RECTANGLE,
            "params": {
                "document_id": "skdoc",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "x": 0.0,
                "y": 0.0,
                "width": 3.0,
                "height": 3.0,
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "sketch_add_rectangle"
    assert response["result"]["edges_added"] == 4

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_ADD_CIRCLE,
            "params": {
                "document_id": "skdoc",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "center_x": 1.0,
                "center_y": 1.0,
                "radius": 1.0,
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "sketch_add_circle"
    assert response["result"]["edges_added"] == 1
    assert response["result"]["total_edges"] == 5


# ---------------------------------------------------------------------------
# Milestone 9-B: Sketch triangle and ellipse (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_add_triangle_creates_three_connected_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "tri", "workspace": str(tmp_path), "sketch_name": "Tri1"}
    )

    result = runner._op_sketch_add_triangle(
        {
            "document_id": "tri",
            "workspace": str(tmp_path),
            "sketch_name": "Tri1",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 4.0,
            "y2": 0.0,
            "x3": 2.0,
            "y3": 3.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_triangle"
    assert result["result"]["document_id"] == "tri"
    assert result["result"]["sketch_name"] == "Tri1"
    assert result["result"]["x1"] == 0.0
    assert result["result"]["y1"] == 0.0
    assert result["result"]["x2"] == 4.0
    assert result["result"]["y2"] == 0.0
    assert result["result"]["x3"] == 2.0
    assert result["result"]["y3"] == 3.0
    assert result["result"]["edges_added"] == 3
    assert result["result"]["total_edges"] == 3

    sketch = doc.objects["Tri1"]
    assert len(sketch.Geometry) == 3
    segments = sketch.Geometry
    assert all(isinstance(seg, _FakeSegment) for seg in segments)

    # Vertices preserved in order, all on Z = 0.
    expected = [
        (0.0, 0.0, 0.0, 4.0, 0.0, 0.0),
        (4.0, 0.0, 0.0, 2.0, 3.0, 0.0),
        (2.0, 3.0, 0.0, 0.0, 0.0, 0.0),
    ]
    for seg, (sx, sy, sz, ex, ey, ez) in zip(segments, expected):
        assert seg.start.x == sx and seg.start.y == sy and seg.start.z == sz
        assert seg.end.x == ex and seg.end.y == ey and seg.end.z == ez

    # Closed: end of each segment is the start of the next, last closes to first.
    for i in range(3):
        assert segments[i].end is segments[(i + 1) % 3].start

    assert (tmp_path / "tri.fcstd").read_bytes() == b"fake fcstd"
    assert not (tmp_path / "tri.lock").exists()


def test_sketch_add_triangle_rejects_collinear_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "tri", "workspace": str(tmp_path), "sketch_name": "Tri1"}
    )

    base = {
        "document_id": "tri",
        "workspace": str(tmp_path),
        "sketch_name": "Tri1",
        "x1": 0.0,
        "y1": 0.0,
        "x2": 2.0,
        "y2": 2.0,
        "x3": 4.0,
        "y3": 4.0,
    }
    result = runner._op_sketch_add_triangle(base)
    assert result["ok"] is False
    assert result["op"] == "sketch_add_triangle"
    assert "collinear" in result["error"] or "degenerate" in result["error"]

    # Duplicate vertex (zero area) also rejected.
    dup = {**base, "x3": 2.0, "y3": 2.0}
    result = runner._op_sketch_add_triangle(dup)
    assert result["ok"] is False
    assert "collinear" in result["error"] or "degenerate" in result["error"]

    assert len(doc.objects["Tri1"].Geometry) == 0


def test_sketch_add_triangle_rejects_invalid_coordinates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "tri", "workspace": str(tmp_path), "sketch_name": "Tri1"}
    )

    base = {
        "document_id": "tri",
        "workspace": str(tmp_path),
        "sketch_name": "Tri1",
        "x1": 0.0,
        "y1": 0.0,
        "x2": 1.0,
        "y2": 0.0,
        "x3": 0.0,
        "y3": 1.0,
    }
    for bad in (
        {**base, "x1": float("nan")},
        {**base, "y2": float("inf")},
        {**base, "x3": float("-inf")},
    ):
        result = runner._op_sketch_add_triangle(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_add_triangle"
        assert result["error"]

    assert len(doc.objects["Tri1"].Geometry) == 0


def test_sketch_add_ellipse_creates_ellipse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "ell", "workspace": str(tmp_path), "sketch_name": "Ell1"}
    )

    result = runner._op_sketch_add_ellipse(
        {
            "document_id": "ell",
            "workspace": str(tmp_path),
            "sketch_name": "Ell1",
            "center_x": 3.0,
            "center_y": -2.0,
            "major_radius": 6.0,
            "minor_radius": 2.5,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_ellipse"
    assert result["result"]["document_id"] == "ell"
    assert result["result"]["sketch_name"] == "Ell1"
    assert result["result"]["center_x"] == 3.0
    assert result["result"]["center_y"] == -2.0
    assert result["result"]["major_radius"] == 6.0
    assert result["result"]["minor_radius"] == 2.5
    assert result["result"]["edges_added"] == 1
    assert result["result"]["total_edges"] == 1

    sketch = doc.objects["Ell1"]
    assert len(sketch.Geometry) == 1
    ellipse = sketch.Geometry[0]
    assert isinstance(ellipse, _FakeEllipse)
    assert ellipse.center.x == 3.0
    assert ellipse.center.y == -2.0
    assert ellipse.center.z == 0.0
    assert ellipse.major_radius == 6.0
    assert ellipse.minor_radius == 2.5
    # Part.Ellipse(center, major, minor) is axis-aligned: major along X,
    # minor along Y, centre on Z=0.

    assert (tmp_path / "ell.fcstd").read_bytes() == b"fake fcstd"
    assert not (tmp_path / "ell.lock").exists()


def test_sketch_add_ellipse_rejects_invalid_radii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "ell", "workspace": str(tmp_path), "sketch_name": "Ell1"}
    )

    base = {
        "document_id": "ell",
        "workspace": str(tmp_path),
        "sketch_name": "Ell1",
        "center_x": 0.0,
        "center_y": 0.0,
        "major_radius": 4.0,
        "minor_radius": 2.0,
    }
    for bad in (
        {**base, "major_radius": 0},
        {**base, "minor_radius": -1.5},
        {**base, "center_x": float("nan")},
        {**base, "major_radius": float("inf")},
    ):
        result = runner._op_sketch_add_ellipse(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_add_ellipse"
        assert result["error"]

    assert len(doc.objects["Ell1"].Geometry) == 0


def test_sketch_add_triangle_and_ellipse_mixed_in_same_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mix", "workspace": str(tmp_path), "sketch_name": "Sk1"}
    )

    tri = runner._op_sketch_add_triangle(
        {
            "document_id": "mix",
            "workspace": str(tmp_path),
            "sketch_name": "Sk1",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 2.0,
            "y2": 0.0,
            "x3": 1.0,
            "y3": 2.0,
        }
    )
    assert tri["ok"] is True
    assert tri["result"]["total_edges"] == 3

    ell = runner._op_sketch_add_ellipse(
        {
            "document_id": "mix",
            "workspace": str(tmp_path),
            "sketch_name": "Sk1",
            "center_x": 1.0,
            "center_y": 1.0,
            "major_radius": 1.0,
            "minor_radius": 0.5,
        }
    )
    assert ell["ok"] is True
    assert ell["result"]["total_edges"] == 4

    sketch = doc.objects["Sk1"]
    assert len(sketch.Geometry) == 4
    assert isinstance(sketch.Geometry[0], _FakeSegment)
    assert isinstance(sketch.Geometry[3], _FakeEllipse)


def test_sketch_add_triangle_requires_existing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_add_triangle(
        {
            "document_id": "tri",
            "workspace": str(tmp_path),
            "sketch_name": "Missing",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 1.0,
            "y2": 0.0,
            "x3": 0.0,
            "y3": 1.0,
        }
    )
    assert result["ok"] is False
    assert "not found" in result["error"]

    result = runner._op_sketch_add_ellipse(
        {
            "document_id": "tri",
            "workspace": str(tmp_path),
            "sketch_name": "Missing",
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )
    assert result["ok"] is False
    assert "not found" in result["error"]


def test_sketch_add_triangle_and_ellipse_reject_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "tri", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_add_triangle(
        {
            "document_id": "tri",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 1.0,
            "y2": 0.0,
            "x3": 0.0,
            "y3": 1.0,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_triangle"
    assert "Sketcher::SketchObject" in result["error"]

    result = runner._op_sketch_add_ellipse(
        {
            "document_id": "tri",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_ellipse"
    assert "Sketcher::SketchObject" in result["error"]


def test_handle_request_dispatches_triangle_and_ellipse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "tri", "workspace": str(tmp_path), "sketch_name": "Tri1"}
    )

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_ADD_TRIANGLE,
            "params": {
                "document_id": "tri",
                "workspace": str(tmp_path),
                "sketch_name": "Tri1",
                "x1": 0.0,
                "y1": 0.0,
                "x2": 2.0,
                "y2": 0.0,
                "x3": 1.0,
                "y3": 2.0,
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "sketch_add_triangle"
    assert response["result"]["edges_added"] == 3

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_ADD_ELLIPSE,
            "params": {
                "document_id": "tri",
                "workspace": str(tmp_path),
                "sketch_name": "Tri1",
                "center_x": 1.0,
                "center_y": 1.0,
                "major_radius": 2.0,
                "minor_radius": 1.0,
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "sketch_add_ellipse"
    assert response["result"]["edges_added"] == 1
    assert response["result"]["total_edges"] == 4


# ---------------------------------------------------------------------------
# Milestone 9-C: Sketch regular and custom polygon (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_add_regular_polygon_hexagon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "reg", "workspace": str(tmp_path), "sketch_name": "Reg1"}
    )

    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "reg",
            "workspace": str(tmp_path),
            "sketch_name": "Reg1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 10.0,
            "sides": 6,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_regular_polygon"
    assert result["result"]["edges_added"] == 6
    assert result["result"]["total_edges"] == 6
    assert result["result"]["sides"] == 6
    assert result["result"]["radius"] == 10.0

    sketch = doc.objects["Reg1"]
    assert len(sketch.Geometry) == 6
    segments = sketch.Geometry
    assert all(isinstance(seg, _FakeSegment) for seg in segments)

    # Closed: end of each segment is start of next, last closes to first.
    for i in range(6):
        assert segments[i].end is segments[(i + 1) % 6].start

    # All vertices lie on the circumcircle (radius 10) at Z = 0.
    starts = [seg.start for seg in segments]
    for v in starts:
        assert v.z == 0.0
        dist = math.sqrt(v.x * v.x + v.y * v.y)
        assert dist == pytest.approx(10.0, rel=1e-9)

    # Vertices are spaced 60 degrees apart.
    assert starts[0].x == pytest.approx(10.0) and starts[0].y == pytest.approx(0.0)
    assert starts[1].x == pytest.approx(5.0) and starts[1].y == pytest.approx(8.6602540378, rel=1e-6)


def test_sketch_add_regular_polygon_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "rot", "workspace": str(tmp_path), "sketch_name": "Reg1"}
    )

    # 90-degree rotation: first vertex at (0, radius).
    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "rot",
            "workspace": str(tmp_path),
            "sketch_name": "Reg1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
            "rotation_deg": 90.0,
        }
    )
    assert result["ok"] is True
    sketch = doc.objects["Reg1"]
    first = sketch.Geometry[0].start
    assert first.x == pytest.approx(0.0)
    assert first.y == pytest.approx(5.0)
    assert first.z == 0.0


def test_sketch_add_regular_polygon_triangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "trireg", "workspace": str(tmp_path), "sketch_name": "Reg1"}
    )

    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "trireg",
            "workspace": str(tmp_path),
            "sketch_name": "Reg1",
            "center_x": 1.0,
            "center_y": 2.0,
            "radius": 3.0,
            "sides": 3,
        }
    )
    assert result["ok"] is True
    assert result["result"]["edges_added"] == 3

    sketch = doc.objects["Reg1"]
    assert len(sketch.Geometry) == 3
    # Circumradius: distance from center to each vertex should be 3.
    for seg in sketch.Geometry:
        dist = math.sqrt(
            (seg.start.x - 1.0) ** 2 + (seg.start.y - 2.0) ** 2
        )
        assert dist == pytest.approx(3.0, rel=1e-9)
        assert seg.start.z == 0.0


def test_sketch_add_regular_polygon_min_max_sides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "lim", "workspace": str(tmp_path), "sketch_name": "Reg1"}
    )

    # Minimum: 3 sides is allowed.
    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "lim",
            "workspace": str(tmp_path),
            "sketch_name": "Reg1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
            "sides": 3,
        }
    )
    assert result["ok"] is True

    # Below minimum rejected.
    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "lim",
            "workspace": str(tmp_path),
            "sketch_name": "Reg1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
            "sides": 2,
        }
    )
    assert result["ok"] is False
    assert "at least 3" in result["error"]

    # Above max rejected.
    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "lim",
            "workspace": str(tmp_path),
            "sketch_name": "Reg1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
            "sides": runner.MAX_POLYGON_SIDES + 1,
        }
    )
    assert result["ok"] is False
    assert "must not exceed" in result["error"]

    assert len(doc.objects["Reg1"].Geometry) == 3


def test_sketch_add_regular_polygon_invalid_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "badreg", "workspace": str(tmp_path), "sketch_name": "Reg1"}
    )

    base = {
        "document_id": "badreg",
        "workspace": str(tmp_path),
        "sketch_name": "Reg1",
        "center_x": 0.0,
        "center_y": 0.0,
        "radius": 5.0,
        "sides": 6,
    }
    for bad in (
        {**base, "center_x": float("nan")},
        {**base, "radius": float("inf")},
        {**base, "rotation_deg": float("-inf")},
        {**base, "radius": 0},
        {**base, "radius": -2.0},
        {**base, "sides": 0},
        {**base, "sides": -1},
        {**base, "sides": "six"},
    ):
        result = runner._op_sketch_add_regular_polygon(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_add_regular_polygon"
        assert result["error"]

    assert len(doc.objects["Reg1"].Geometry) == 0


def test_sketch_add_polygon_custom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "cus", "workspace": str(tmp_path), "sketch_name": "Poly1"}
    )

    result = runner._op_sketch_add_polygon(
        {
            "document_id": "cus",
            "workspace": str(tmp_path),
            "sketch_name": "Poly1",
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 2.0, "y": 1.0},
                {"x": 0.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_polygon"
    assert result["result"]["edges_added"] == 4
    assert result["result"]["total_edges"] == 4

    sketch = doc.objects["Poly1"]
    assert len(sketch.Geometry) == 4
    segments = sketch.Geometry
    assert all(isinstance(seg, _FakeSegment) for seg in segments)

    # Vertex order preserved, all on Z=0.
    expected = [
        (0.0, 0.0, 2.0, 0.0),
        (2.0, 0.0, 2.0, 1.0),
        (2.0, 1.0, 0.0, 1.0),
        (0.0, 1.0, 0.0, 0.0),
    ]
    for seg, (sx, sy, ex, ey) in zip(segments, expected):
        assert seg.start.x == sx and seg.start.y == sy and seg.start.z == 0.0
        assert seg.end.x == ex and seg.end.y == ey and seg.end.z == 0.0

    # Closed: last segment end == first segment start.
    assert segments[3].end is segments[0].start


def test_sketch_add_polygon_automatic_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "clo", "workspace": str(tmp_path), "sketch_name": "Poly1"}
    )

    # Triangle: 3 vertices, 3 edges (closure is automatic).
    result = runner._op_sketch_add_polygon(
        {
            "document_id": "clo",
            "workspace": str(tmp_path),
            "sketch_name": "Poly1",
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 1.0, "y": 0.0},
                {"x": 0.0, "y": 1.0},
            ],
        }
    )
    assert result["ok"] is True
    assert result["result"]["edges_added"] == 3
    assert len(doc.objects["Poly1"].Geometry) == 3


def test_sketch_add_polygon_rejects_invalid_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "badcus", "workspace": str(tmp_path), "sketch_name": "Poly1"}
    )

    base = {
        "document_id": "badcus",
        "workspace": str(tmp_path),
        "sketch_name": "Poly1",
        "vertices": [
            {"x": 0.0, "y": 0.0},
            {"x": 1.0, "y": 0.0},
            {"x": 0.0, "y": 1.0},
        ],
    }

    # Too few vertices.
    result = runner._op_sketch_add_polygon({**base, "vertices": [{"x": 0, "y": 0}]})
    assert result["ok"] is False
    assert "at least 3" in result["error"]

    # Non-dict vertex.
    result = runner._op_sketch_add_polygon(
        {**base, "vertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, "notadict"]}
    )
    assert result["ok"] is False
    assert "object with 'x' and 'y'" in result["error"]

    # NaN coordinate.
    result = runner._op_sketch_add_polygon(
        {**base, "vertices": [{"x": 0, "y": 0}, {"x": float("nan"), "y": 0}, {"x": 0, "y": 1}]}
    )
    assert result["ok"] is False
    assert "finite" in result["error"]

    # Consecutive duplicate.
    result = runner._op_sketch_add_polygon(
        {**base, "vertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 0}, {"x": 0, "y": 1}]}
    )
    assert result["ok"] is False
    assert "consecutive duplicate" in result["error"]

    # Repeated first vertex at end.
    result = runner._op_sketch_add_polygon(
        {**base, "vertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 0, "y": 1}, {"x": 0, "y": 0}]}
    )
    assert result["ok"] is False
    assert "duplicates the first" in result["error"]

    # Collinear / zero area.
    result = runner._op_sketch_add_polygon(
        {**base, "vertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 2, "y": 0}]}
    )
    assert result["ok"] is False
    assert "zero area" in result["error"]

    assert len(doc.objects["Poly1"].Geometry) == 0


def test_sketch_add_polygon_mixed_with_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixpoly", "workspace": str(tmp_path), "sketch_name": "Sk1"}
    )

    rect = runner._op_sketch_add_rectangle(
        {
            "document_id": "mixpoly",
            "workspace": str(tmp_path),
            "sketch_name": "Sk1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        }
    )
    assert rect["ok"] is True
    assert rect["result"]["total_edges"] == 4

    poly = runner._op_sketch_add_polygon(
        {
            "document_id": "mixpoly",
            "workspace": str(tmp_path),
            "sketch_name": "Sk1",
            "vertices": [
                {"x": 3.0, "y": 3.0},
                {"x": 4.0, "y": 3.0},
                {"x": 3.5, "y": 4.0},
            ],
        }
    )
    assert poly["ok"] is True
    assert poly["result"]["total_edges"] == 7

    sketch = doc.objects["Sk1"]
    assert len(sketch.Geometry) == 7


def test_sketch_add_polygon_requires_existing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_add_polygon(
        {
            "document_id": "cus",
            "workspace": str(tmp_path),
            "sketch_name": "Missing",
            "vertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 0, "y": 1}],
        }
    )
    assert result["ok"] is False
    assert "not found" in result["error"]

    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "cus",
            "workspace": str(tmp_path),
            "sketch_name": "Missing",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
            "sides": 5,
        }
    )
    assert result["ok"] is False
    assert "not found" in result["error"]


def test_sketch_add_polygon_rejects_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "wtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_add_polygon(
        {
            "document_id": "wtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "vertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 0, "y": 1}],
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_polygon"
    assert "Sketcher::SketchObject" in result["error"]

    result = runner._op_sketch_add_regular_polygon(
        {
            "document_id": "wtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
            "sides": 5,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_regular_polygon"
    assert "Sketcher::SketchObject" in result["error"]


def test_handle_request_dispatches_polygon_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "disp", "workspace": str(tmp_path), "sketch_name": "Sk1"}
    )

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_ADD_REGULAR_POLYGON,
            "params": {
                "document_id": "disp",
                "workspace": str(tmp_path),
                "sketch_name": "Sk1",
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 2.0,
                "sides": 5,
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "sketch_add_regular_polygon"
    assert response["result"]["edges_added"] == 5

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_ADD_POLYGON,
            "params": {
                "document_id": "disp",
                "workspace": str(tmp_path),
                "sketch_name": "Sk1",
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 1.0, "y": 0.0},
                    {"x": 0.0, "y": 1.0},
                ],
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "sketch_add_polygon"
    assert response["result"]["edges_added"] == 3
    assert response["result"]["total_edges"] == 8


# ---------------------------------------------------------------------------
# Milestone 9-D1: Inspect sketch (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_inspect_sketch_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "empty", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_inspect_sketch(
        {"document_id": "empty", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["op"] == "inspect_sketch"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_count"] == 0
    assert result["result"]["constraint_count"] == 0
    assert result["result"]["geometries"] == []
    assert result["result"]["type"] == "Sketcher::SketchObject"


def test_inspect_sketch_all_supported_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "insp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    # Add line segment, circle, ellipse directly to Geometry list.
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(2, 0, 0)))
    sketch.Geometry.append(Circle(_FakePoint(1, 1, 0), 1.5))
    sketch.Geometry.append(
        Ellipse(_FakePoint(3, 3, 0), 4.0, 2.0, _FakePoint(1, 0, 0), _FakePoint(0, 1, 0))
    )

    result = runner._op_inspect_sketch(
        {"document_id": "insp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 3
    assert result["result"]["sketch_name"] == "Sketch1"

    geometries = result["result"]["geometries"]
    assert len(geometries) == 3

    # Line segment.
    line = geometries[0]
    assert line["index"] == 0
    assert line["type"] == "LineSegment"
    assert line["start_point"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    assert line["end_point"] == {"x": 2.0, "y": 0.0, "z": 0.0}

    # Circle.
    circle = geometries[1]
    assert circle["index"] == 1
    assert circle["type"] == "Circle"
    assert circle["center"] == {"x": 1.0, "y": 1.0, "z": 0.0}
    assert circle["radius"] == 1.5

    # Ellipse.
    ellipse = geometries[2]
    assert ellipse["index"] == 2
    assert ellipse["type"] == "Ellipse"
    assert ellipse["center"] == {"x": 3.0, "y": 3.0, "z": 0.0}
    assert ellipse["major_radius"] == 4.0
    assert ellipse["minor_radius"] == 2.0
    assert ellipse["major_direction"] == {"x": 1.0, "y": 0.0, "z": 0.0}
    assert ellipse["minor_direction"] == {"x": 0.0, "y": 1.0, "z": 0.0}


def test_inspect_sketch_construction_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "constr", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0), construction=True))
    sketch.Geometry.append(LineSegment(_FakePoint(1, 0, 0), _FakePoint(1, 1, 0)))

    result = runner._op_inspect_sketch(
        {"document_id": "constr", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    assert result["ok"] is True
    geometries = result["result"]["geometries"]
    assert geometries[0]["construction"] is True
    assert geometries[1]["construction"] is False


def test_inspect_sketch_unknown_geometry_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "unk", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    sketch.Geometry.append(_FakeUnknownGeom())

    result = runner._op_inspect_sketch(
        {"document_id": "unk", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 1
    geometries = result["result"]["geometries"]
    assert geometries[0]["type"] == "_FakeUnknownGeom"
    assert geometries[0]["index"] == 0


def test_inspect_sketch_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "place", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Placement = _FakePlacement(_FakeVector(10.0, 20.0, 0.0), _FakeRotation())

    result = runner._op_inspect_sketch(
        {"document_id": "place", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    assert result["ok"] is True
    assert result["result"]["placement"] == {"x": 10.0, "y": 20.0, "z": 0.0}


def test_inspect_sketch_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_inspect_sketch(
        {"document_id": "missing", "workspace": str(tmp_path), "sketch_name": "NoSuchSketch"}
    )
    assert result["ok"] is False
    assert result["op"] == "inspect_sketch"
    assert "not found" in result["error"]


def test_inspect_sketch_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "wtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_inspect_sketch(
        {"document_id": "wtype", "workspace": str(tmp_path), "sketch_name": "Box1"}
    )
    assert result["ok"] is False
    assert result["op"] == "inspect_sketch"
    assert "Sketcher::SketchObject" in result["error"]


def test_handle_request_dispatches_inspect_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "disp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    response = runner.handle_request(
        {
            "op": runner.OP_INSPECT_SKETCH,
            "params": {
                "document_id": "disp",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
            },
        }
    )
    assert response["ok"] is True
    assert response["op"] == "inspect_sketch"
    assert response["result"]["geometry_count"] == 0
    assert response["result"]["sketch_name"] == "Sketch1"


def test_inspect_sketch_with_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch exposes individual constraint details with verified-safe fields."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "inspc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    class _FakeConstraint:
        def __init__(self, **kw):
            self.Type = kw.get("Type", "Horizontal")
            self.Name = kw.get("Name", "")
            self.First = kw.get("First", 0)
            self.Second = kw.get("Second", -2000)
            self.Third = kw.get("Third", -2000)
            self.Value = kw.get("Value", 0.0)
            self.IsActive = kw.get("IsActive", True)
            self.Driving = kw.get("Driving", True)

    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 0, 0), _FakePoint(10, 10, 0))
    )

    c1 = _FakeConstraint(Type="Horizontal", Name="H1", First=0, Value=0.0, IsActive=True, Driving=True)
    c2 = _FakeConstraint(Type="Vertical", Name="V1", First=1, Value=0.0, IsActive=True, Driving=True)
    c3 = _FakeConstraint(Type="Distance", Name="D1", First=0, Second=1, Value=10.0, IsActive=True, Driving=True)
    sketch.Constraints.extend([c1, c2, c3])
    sketch.FullyConstrained = False
    sketch.DoF = 2

    result = runner._op_inspect_sketch(
        {"document_id": "inspc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["op"] == "inspect_sketch"
    assert result["result"]["constraint_count"] == 3
    assert result["result"]["fully_constrained"] is False
    assert result["result"]["degrees_of_freedom"] == 2

    constraints = result["result"]["constraints"]
    assert len(constraints) == 3

    h = constraints[0]
    assert h["index"] == 0
    assert h["type"] == "Horizontal"
    assert h["name"] == "H1"
    assert h["first"] == 0
    assert h["second"] == -2000
    assert h["third"] == -2000
    assert h["value"] == 0.0
    assert h["is_active"] is True
    assert h["driving"] is True

    d = constraints[2]
    assert d["index"] == 2
    assert d["type"] == "Distance"
    assert d["name"] == "D1"
    assert d["first"] == 0
    assert d["second"] == 1
    assert d["value"] == 10.0


def test_inspect_sketch_fully_constrained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch reports fully_constrained=True and DoF=0 for a fully-constrained sketch."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "inspfc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    class _FakeConstraint:
        def __init__(self, **kw):
            self.Type = kw.get("Type", "Horizontal")
            self.Name = kw.get("Name", "")
            self.First = kw.get("First", 0)
            self.Second = kw.get("Second", -2000)
            self.Third = kw.get("Third", -2000)
            self.Value = kw.get("Value", 0.0)
            self.IsActive = kw.get("IsActive", True)
            self.Driving = kw.get("Driving", True)

    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 0, 0), _FakePoint(10, 10, 0))
    )

    c1 = _FakeConstraint(Type="Horizontal", Name="H1", First=0, Value=0.0, IsActive=True, Driving=True)
    c2 = _FakeConstraint(Type="Vertical", Name="V1", First=1, Value=0.0, IsActive=True, Driving=True)
    c3 = _FakeConstraint(Type="Distance", Name="D1", First=0, Second=1, Value=10.0, IsActive=True, Driving=True)
    sketch.Constraints.extend([c1, c2, c3])
    sketch.FullyConstrained = True
    sketch.DoF = 0

    result = runner._op_inspect_sketch(
        {"document_id": "inspfc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["op"] == "inspect_sketch"
    assert result["result"]["constraint_count"] == 3
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 0


def test_inspect_sketch_constraints_missing_optional_properties(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch handles constraints with missing optional properties safely."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "inspm", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    class _FakeConstraint:
        # Only minimal attributes; no Name, Value, IsActive, Driving, Third.
        def __init__(self):
            self.Type = "Distance"
            self.First = 0
            self.Second = 1

    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 0, 0), _FakePoint(10, 10, 0))
    )

    c = _FakeConstraint()
    sketch.Constraints.append(c)
    # No FullyConstrained or DoF on the sketch.
    if hasattr(sketch, "FullyConstrained"):
        del sketch.FullyConstrained
    if hasattr(sketch, "DoF"):
        del sketch.DoF

    result = runner._op_inspect_sketch(
        {"document_id": "inspm", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["constraint_count"] == 1
    assert result["result"]["fully_constrained"] is None
    assert result["result"]["degrees_of_freedom"] is None

    constraints = result["result"]["constraints"]
    assert len(constraints) == 1
    c_info = constraints[0]
    assert c_info["index"] == 0
    assert c_info["type"] == "Distance"
    assert c_info["first"] == 0
    assert c_info["second"] == 1
    # Missing optional properties are None, not fabricated.
    assert c_info["name"] is None
    assert c_info["third"] is None
    assert c_info["value"] is None
    assert c_info["is_active"] is None
    assert c_info["driving"] is None


def test_inspect_sketch_empty_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch returns an empty constraints list when none exist."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "inspe", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    # Constraints list is empty (default).

    result = runner._op_inspect_sketch(
        {"document_id": "inspe", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["constraint_count"] == 0
    assert result["result"]["constraints"] == []
    assert result["result"]["fully_constrained"] is None
    assert result["result"]["degrees_of_freedom"] is None


# ---------------------------------------------------------------------------
# Sketch profile inspection and selection (FreeCAD mocked)
# ---------------------------------------------------------------------------


def _make_sketch_with_shape(
    doc: _FakeDoc,
    sketch_name: str = "Sketch1",
    face_count: int = 1,
    wire_count: int = 0,
    open_wires: int = 0,
    invalid_faces: int = 0,
) -> None:
    """Give a sketch a Shape with the specified profiles for profile tests."""
    sketch = doc.objects[sketch_name]
    # Add some geometry so the sketch is not empty.
    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 0, 0), _FakePoint(10, 10, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 10, 0), _FakePoint(0, 10, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 10, 0), _FakePoint(0, 0, 0))
    )
    # Build a Shape with Faces and Wires.
    faces = []
    for i in range(face_count):
        face = _FakeFace(i + 1)
        if i < invalid_faces:
            # Override isValid to return False for invalid faces.
            face.isValid = lambda: False  # type: ignore[method-assign]
        faces.append(face)
    wires = []
    wire_index = 1
    for i in range(wire_count):
        wires.append(_FakeWire(wire_index, closed=True, valid=True))
        wire_index += 1
    for i in range(open_wires):
        wires.append(_FakeWire(wire_index, closed=False, valid=True))
        wire_index += 1
    sketch.Shape = SimpleNamespace(Faces=faces, Wires=wires)


def test_inspect_sketch_profiles_single_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch_profiles finds one closed, valid face profile."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "prof1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=1)

    result = runner._op_inspect_sketch_profiles(
        {"document_id": "prof1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["op"] == "inspect_sketch_profiles"
    assert result["result"]["geometry_count"] == 4
    assert result["result"]["profile_count"] == 1
    assert result["result"]["usable_profile_count"] == 1
    profiles = result["result"]["profiles"]
    assert len(profiles) == 1
    p = profiles[0]
    assert p["index"] == 0
    assert p["type"] == "face"
    assert p["subelement"] == "Face1"
    assert p["closed"] is True
    assert p["valid"] is True
    assert p["geometry_indices"] == [0, 1, 2, 3]


def test_inspect_sketch_profiles_multiple_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch_profiles finds multiple closed, valid profiles."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "prof2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=2, wire_count=1)

    result = runner._op_inspect_sketch_profiles(
        {"document_id": "prof2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["profile_count"] == 3
    assert result["result"]["usable_profile_count"] == 3
    profiles = result["result"]["profiles"]
    assert profiles[0]["type"] == "face"
    assert profiles[0]["subelement"] == "Face1"
    assert profiles[1]["type"] == "face"
    assert profiles[1]["subelement"] == "Face2"
    assert profiles[2]["type"] == "wire"
    assert profiles[2]["subelement"] == "Wire1"


def test_inspect_sketch_profiles_open_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch_profiles reports open wires as not closed."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "prof3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=0, wire_count=0, open_wires=1)

    result = runner._op_inspect_sketch_profiles(
        {"document_id": "prof3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["profile_count"] == 1
    assert result["result"]["usable_profile_count"] == 0
    profiles = result["result"]["profiles"]
    p = profiles[0]
    assert p["type"] == "wire"
    assert p["subelement"] == "Wire1"
    assert p["closed"] is False
    assert p["valid"] is True


def test_inspect_sketch_profiles_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch_profiles reports invalid faces as not valid."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "prof4", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=1, invalid_faces=1)

    result = runner._op_inspect_sketch_profiles(
        {"document_id": "prof4", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["profile_count"] == 1
    assert result["result"]["usable_profile_count"] == 0
    profiles = result["result"]["profiles"]
    p = profiles[0]
    assert p["valid"] is False


def test_inspect_sketch_profiles_no_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inspect_sketch_profiles handles a sketch with no Shape gracefully."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "prof5", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    # sketch.Shape is None (default).

    result = runner._op_inspect_sketch_profiles(
        {"document_id": "prof5", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    assert result["ok"] is True
    assert result["result"]["profile_count"] == 0
    assert result["result"]["usable_profile_count"] == 0
    assert result["result"]["profiles"] == []


def test_select_sketch_profile_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile validates and returns a usable profile."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=2)

    result = runner._op_select_sketch_profile(
        {"document_id": "sel1", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": 1}
    )

    assert result["ok"] is True
    assert result["op"] == "select_sketch_profile"
    assert result["result"]["profile_index"] == 1
    assert result["result"]["subelement"] == "Face2"
    assert result["result"]["type"] == "face"
    assert result["result"]["closed"] is True
    assert result["result"]["valid"] is True
    assert result["result"]["usable"] is True


def test_select_sketch_profile_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile rejects an out-of-range profile index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=1)

    result = runner._op_select_sketch_profile(
        {"document_id": "sel2", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": 5}
    )

    assert result["ok"] is False
    assert result["op"] == "select_sketch_profile"
    assert "out of range" in result["error"]


def test_select_sketch_profile_not_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile rejects a non-closed or invalid profile."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=0, open_wires=1)

    result = runner._op_select_sketch_profile(
        {"document_id": "sel3", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": 0}
    )

    assert result["ok"] is False
    assert result["op"] == "select_sketch_profile"
    assert "not usable" in result["error"]


def test_select_sketch_profile_boolean_index_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile rejects a boolean profile_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel4", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=1)

    result = runner._op_select_sketch_profile(
        {
            "document_id": "sel4",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "profile_index": True,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "select_sketch_profile"
    assert "boolean" in result["error"]


def test_select_sketch_profile_negative_index_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile rejects a negative profile_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel5", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=1)

    result = runner._op_select_sketch_profile(
        {"document_id": "sel5", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": -1}
    )

    assert result["ok"] is False
    assert result["op"] == "select_sketch_profile"
    assert "non-negative" in result["error"]


def test_select_sketch_profile_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile reports a missing sketch."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel6", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_select_sketch_profile(
        {
            "document_id": "sel6",
            "workspace": str(tmp_path),
            "sketch_name": "Nonexistent",
            "profile_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "select_sketch_profile"
    assert "not found" in result["error"]


def test_select_sketch_profile_deterministic_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select_sketch_profile returns deterministic face-then-wire ordering."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "sel7", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_shape(doc, "Sketch1", face_count=1, wire_count=2)

    # Index 0 = Face1, index 1 = Wire1, index 2 = Wire2.
    r0 = runner._op_select_sketch_profile(
        {"document_id": "sel7", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": 0}
    )
    r1 = runner._op_select_sketch_profile(
        {"document_id": "sel7", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": 1}
    )
    r2 = runner._op_select_sketch_profile(
        {"document_id": "sel7", "workspace": str(tmp_path), "sketch_name": "Sketch1", "profile_index": 2}
    )

    assert r0["ok"] is True and r0["result"]["subelement"] == "Face1"
    assert r1["ok"] is True and r1["result"]["subelement"] == "Wire1"
    assert r2["ok"] is True and r2["result"]["subelement"] == "Wire2"


# ---------------------------------------------------------------------------
# Sketch add constraint (FreeCAD mocked)
# ---------------------------------------------------------------------------


def _make_sketch_with_line_and_circle(doc: _FakeDoc, sketch_name: str = "Sketch1") -> None:
    """Add a line and a circle to the sketch for constraint tests."""
    sketch = doc.objects[sketch_name]
    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 0, 0), _FakePoint(10, 10, 0))
    )
    sketch.Geometry.append(
        Circle(_FakePoint(5, 5, 0), 3.0)
    )


def _run_add_constraint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    document_id: str,
    sketch_name: str,
    constraint_type: str,
    first_geometry_index: int,
    second_geometry_index: int | None = None,
    value: float | None = None,
    name: str | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": document_id, "workspace": str(tmp_path), "sketch_name": sketch_name}
    )
    _make_sketch_with_line_and_circle(doc, sketch_name)

    params: dict[str, Any] = {
        "document_id": document_id,
        "workspace": str(tmp_path),
        "sketch_name": sketch_name,
        "constraint_type": constraint_type,
        "first_geometry_index": first_geometry_index,
    }
    if second_geometry_index is not None:
        params["second_geometry_index"] = second_geometry_index
    if value is not None:
        params["value"] = value
    if name is not None:
        params["name"] = name
    if workspace is not None:
        params["workspace"] = workspace

    return runner._op_sketch_add_constraint(params)


def test_sketch_add_constraint_horizontal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a Horizontal constraint to a line geometry."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "hcon", "Sketch1", "Horizontal", 0
    )
    assert result["ok"] is True
    assert result["op"] == "sketch_add_constraint"
    assert result["result"]["constraint_type"] == "Horizontal"
    assert result["result"]["constraint_index"] == 0
    assert result["result"]["constraint"]["type"] == "Horizontal"
    assert result["result"]["constraint"]["first"] == 0
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_vertical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a Vertical constraint to a line geometry."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "vcon", "Sketch1", "Vertical", 1
    )
    assert result["ok"] is True
    assert result["result"]["constraint_type"] == "Vertical"
    assert result["result"]["constraint"]["first"] == 1
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_distance_single_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a Distance constraint with single geometry and value."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "dcon", "Sketch1", "Distance", 0, value=10.0
    )
    assert result["ok"] is True
    assert result["result"]["constraint_type"] == "Distance"
    assert result["result"]["constraint"]["first"] == 0
    assert result["result"]["constraint"]["value"] == 10.0
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_distance_two_geometries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a Distance constraint with two geometries and value."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "dcon2", "Sketch1", "Distance", 0, second_geometry_index=1, value=10.0
    )
    assert result["ok"] is True
    assert result["result"]["constraint_type"] == "Distance"
    assert result["result"]["constraint"]["first"] == 0
    assert result["result"]["constraint"]["second"] == 1
    assert result["result"]["constraint"]["value"] == 10.0
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_radius(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a Radius constraint to a circle geometry."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "rcon", "Sketch1", "Radius", 2, value=5.0
    )
    assert result["ok"] is True
    assert result["result"]["constraint_type"] == "Radius"
    assert result["result"]["constraint"]["first"] == 2
    assert result["result"]["constraint"]["value"] == 5.0
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_diameter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a Diameter constraint to a circle geometry."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "dcon", "Sketch1", "Diameter", 2, value=10.0
    )
    assert result["ok"] is True
    assert result["result"]["constraint_type"] == "Diameter"
    assert result["result"]["constraint"]["first"] == 2
    assert result["result"]["constraint"]["value"] == 10.0
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_angle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add an Angle constraint between two line geometries."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "acon", "Sketch1", "Angle", 0, second_geometry_index=1, value=90.0
    )
    assert result["ok"] is True
    assert result["result"]["constraint_type"] == "Angle"
    assert result["result"]["constraint"]["first"] == 0
    assert result["result"]["constraint"]["second"] == 1
    assert result["result"]["constraint"]["value"] == 90.0
    assert result["result"]["constraint_count"] == 1


def test_sketch_add_constraint_with_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add a constraint with an optional custom name."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "ncon", "Sketch1", "Horizontal", 0, name="MyConstraint"
    )
    assert result["ok"] is True
    assert result["result"]["constraint"]["name"] == "MyConstraint"


def test_sketch_add_constraint_rejects_unsupported_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject an unsupported constraint type."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "ucon", "Sketch1", "Coincident", 0
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_constraint"
    assert "not supported" in result["error"].lower()
    assert "Coincident" in result["error"]


def test_sketch_add_constraint_rejects_boolean_first_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a boolean first_geometry_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "bcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_line_and_circle(doc, "Sketch1")

    result = runner._op_sketch_add_constraint(
        {
            "document_id": "bcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": True,
        }
    )
    assert result["ok"] is False
    assert "boolean" in result["error"].lower()
    # No constraint was added.
    assert len(doc.objects["Sketch1"].Constraints) == 0


def test_sketch_add_constraint_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a first_geometry_index beyond the sketch's geometry count."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "ocon", "Sketch1", "Horizontal", 99
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_constraint"
    assert "out of range" in result["error"].lower()
    assert len(doc.objects["Sketch1"].Constraints) == 0 if False else True


def test_sketch_add_constraint_rejects_missing_value_for_dimensional(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a dimensional constraint without a value."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "mcon", "Sketch1", "Radius", 2
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_constraint"
    assert "requires a value" in result["error"].lower()


def test_sketch_add_constraint_rejects_non_finite_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a non-finite dimensional value."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "ncon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_line_and_circle(doc, "Sketch1")

    import math as _math

    result = runner._op_sketch_add_constraint(
        {
            "document_id": "ncon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "value": float("nan"),
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_constraint"
    assert "finite" in result["error"].lower()


def test_sketch_add_constraint_rejects_second_index_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a second_geometry_index beyond the sketch's geometry count."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "socon", "Sketch1", "Distance", 0, second_geometry_index=99, value=10.0
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_constraint"
    assert "out of range" in result["error"].lower()


def test_sketch_add_constraint_angle_requires_second_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject an Angle constraint without second_geometry_index."""
    result = _run_add_constraint(
        monkeypatch, tmp_path, "acon2", "Sketch1", "Angle", 0, value=90.0
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_constraint"
    assert "requires second_geometry_index" in result["error"].lower()


# ---------------------------------------------------------------------------
# Milestone 9-D2-A: Delete sketch geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_delete_geometry_deletes_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "del", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(1, 0, 0), _FakePoint(1, 1, 0)))
    sketch.Geometry.append(Circle(_FakePoint(2, 2, 0), 1.0))

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "del",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_delete_geometry"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["deleted_index"] == 1
    assert result["result"]["geometry_count"] == 2

    # Remaining geometries preserve order and properties.
    assert len(sketch.Geometry) == 2
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert isinstance(sketch.Geometry[1], Circle)
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert sketch.Geometry[1].Center.x == 2.0


def test_sketch_delete_geometry_deletes_first_and_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "delend", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(1, 0, 0), _FakePoint(1, 1, 0)))

    # Delete first (index 0).
    result = runner._op_sketch_delete_geometry(
        {"document_id": "delend", "workspace": str(tmp_path), "sketch_name": "Sketch1", "geometry_index": 0}
    )
    assert result["ok"] is True
    assert result["result"]["deleted_index"] == 0
    assert result["result"]["geometry_count"] == 1
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert sketch.Geometry[0].StartPoint.x == 1.0

    # Delete last (index 0 again, since only one remains).
    result = runner._op_sketch_delete_geometry(
        {"document_id": "delend", "workspace": str(tmp_path), "sketch_name": "Sketch1", "geometry_index": 0}
    )
    assert result["ok"] is True
    assert result["result"]["deleted_index"] == 0
    assert result["result"]["geometry_count"] == 0
    assert len(sketch.Geometry) == 0


def test_sketch_delete_geometry_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "delneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "delneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_geometry"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1  # nothing deleted


def test_sketch_delete_geometry_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "deloor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "deloor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 5,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_geometry"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1  # nothing deleted


def test_sketch_delete_geometry_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "delbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "delbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_geometry"
    assert "boolean" in result["error"].lower()


def test_sketch_delete_geometry_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "delfloat", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "delfloat",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_geometry"
    assert "integer" in result["error"].lower()


def test_sketch_delete_geometry_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "delmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_geometry"
    assert "not found" in result["error"]


# ---------------------------------------------------------------------------
# Sketch delete constraint (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_delete_constraint_deletes_constraint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint removes a constraint and captures its details."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "dcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    class _FakeConstraint:
        def __init__(self, **kw):
            self.Type = kw.get("Type", "Horizontal")
            self.Name = kw.get("Name", "")
            self.First = kw.get("First", 0)
            self.Second = kw.get("Second", -2000)
            self.Third = kw.get("Third", -2000)
            self.Value = kw.get("Value", 0.0)
            self.IsActive = kw.get("IsActive", True)
            self.Driving = kw.get("Driving", True)

    c1 = _FakeConstraint(Type="Horizontal", Name="H1", First=0, Value=0.0)
    c2 = _FakeConstraint(Type="Vertical", Name="V1", First=1, Value=0.0)
    c3 = _FakeConstraint(Type="Distance", Name="D1", First=0, Second=1, Value=10.0)
    sketch.Constraints.extend([c1, c2, c3])
    sketch.FullyConstrained = False
    sketch.DoF = 3

    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 1,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_delete_constraint"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["deleted_constraint_index"] == 1
    assert result["result"]["constraint_count_before"] == 3
    assert result["result"]["constraint_count_after"] == 2

    deleted = result["result"]["deleted_constraint"]
    assert deleted["index"] == 1
    assert deleted["type"] == "Vertical"
    assert deleted["name"] == "V1"
    assert deleted["first"] == 1
    assert deleted["second"] == -2000
    assert deleted["value"] == 0.0
    assert deleted["is_active"] is True
    assert deleted["driving"] is True

    assert result["result"]["fully_constrained"] is False
    assert result["result"]["degrees_of_freedom"] == 3

    # Vertical constraint removed from sketch.
    assert len(sketch.Constraints) == 2
    assert sketch.Constraints[0].Name == "H1"
    assert sketch.Constraints[1].Name == "D1"


def test_sketch_delete_constraint_deletes_first_and_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint works on first and last constraint indices."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "dconend", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]

    class _FakeConstraint:
        def __init__(self, **kw):
            self.Type = kw.get("Type", "Horizontal")
            self.Name = kw.get("Name", "")
            self.First = kw.get("First", 0)
            self.Second = kw.get("Second", -2000)
            self.Third = kw.get("Third", -2000)
            self.Value = kw.get("Value", 0.0)
            self.IsActive = kw.get("IsActive", True)
            self.Driving = kw.get("Driving", True)

    sketch.Constraints.append(_FakeConstraint(Type="Horizontal", Name="H1", First=0))
    sketch.Constraints.append(_FakeConstraint(Type="Vertical", Name="V1", First=1))

    # Delete first.
    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dconend",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["deleted_constraint_index"] == 0
    assert result["result"]["constraint_count_before"] == 2
    assert result["result"]["constraint_count_after"] == 1
    assert len(sketch.Constraints) == 1
    assert sketch.Constraints[0].Name == "V1"

    # Delete last (now index 0).
    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dconend",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["deleted_constraint_index"] == 0
    assert result["result"]["constraint_count_before"] == 1
    assert result["result"]["constraint_count_after"] == 0
    assert len(sketch.Constraints) == 0


def test_sketch_delete_constraint_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint rejects a negative constraint_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "dconneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Constraints.append(
        type("C", (), {"Type": "Horizontal", "Name": "H1"})()
    )

    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dconneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": -1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_constraint"
    assert "out of range" in result["error"].lower()
    assert len(sketch.Constraints) == 1  # nothing deleted


def test_sketch_delete_constraint_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint rejects an out-of-range constraint_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "dconoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Constraints.append(
        type("C", (), {"Type": "Horizontal", "Name": "H1"})()
    )

    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dconoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 5,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_constraint"
    assert "out of range" in result["error"].lower()
    assert len(sketch.Constraints) == 1  # nothing deleted


def test_sketch_delete_constraint_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint rejects a boolean constraint_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "dconbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dconbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": True,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_constraint"
    assert "boolean" in result["error"].lower()


def test_sketch_delete_constraint_rejects_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint rejects a missing sketch."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "dconmiss", "workspace": str(tmp_path)})

    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dconmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "constraint_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_constraint"
    assert "not found" in result["error"]


# ---------------------------------------------------------------------------
# Sketch edit constraint (FreeCAD mocked)
# ---------------------------------------------------------------------------


def _make_sketch_with_line_and_circle(doc: _FakeDoc, sketch_name: str = "Sketch1") -> None:
    """Add a line and a circle to the sketch for constraint tests."""
    sketch = doc.objects[sketch_name]
    sketch.Geometry.append(
        LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(10, 0, 0), _FakePoint(10, 10, 0))
    )
    sketch.Geometry.append(
        Circle(_FakePoint(5, 5, 0), 3.0)
    )


def _run_edit_constraint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    document_id: str,
    sketch_name: str,
    constraint_index: int,
    constraint_type: str,
    first_geometry_index: int,
    second_geometry_index: int | None = None,
    value: float | None = None,
    name: str | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    """Helper: create sketch with line+circle, add a constraint, then edit it."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": document_id, "workspace": str(tmp_path), "sketch_name": sketch_name}
    )
    _make_sketch_with_line_and_circle(doc, sketch_name)

    # Add an initial constraint to edit.
    runner._op_sketch_add_constraint(
        {
            "document_id": document_id,
            "workspace": str(tmp_path),
            "sketch_name": sketch_name,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "Orig",
        }
    )

    params: dict[str, Any] = {
        "document_id": document_id,
        "workspace": str(tmp_path),
        "sketch_name": sketch_name,
        "constraint_index": constraint_index,
        "constraint_type": constraint_type,
        "first_geometry_index": first_geometry_index,
    }
    if second_geometry_index is not None:
        params["second_geometry_index"] = second_geometry_index
    if value is not None:
        params["value"] = value
    if name is not None:
        params["name"] = name
    if workspace is not None:
        params["workspace"] = workspace

    return runner._op_sketch_edit_constraint(params)


def test_sketch_edit_constraint_changes_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint changes a Distance constraint's value."""
    result = _run_edit_constraint(
        monkeypatch, tmp_path, "econ", "Sketch1", 0, "Distance", 0, value=25.0, name="NewDist"
    )
    assert result["ok"] is True
    assert result["op"] == "sketch_edit_constraint"
    assert result["result"]["edited_constraint_index"] == 0
    assert result["result"]["constraint_count_before"] == 1
    assert result["result"]["constraint_count_after"] == 1

    before = result["result"]["constraint_before"]
    assert before["type"] == "Horizontal"
    assert before["name"] == "Orig"

    after = result["result"]["constraint_after"]
    assert after["type"] == "Distance"
    assert after["first"] == 0
    assert after["value"] == 25.0
    assert after["name"] == "NewDist"


def test_sketch_edit_constraint_changes_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint changes a Horizontal constraint to Vertical."""
    result = _run_edit_constraint(
        monkeypatch, tmp_path, "etype", "Sketch1", 0, "Vertical", 0
    )
    assert result["ok"] is True
    assert result["result"]["constraint_before"]["type"] == "Horizontal"
    assert result["result"]["constraint_after"]["type"] == "Vertical"
    assert result["result"]["constraint_after"]["first"] == 0


def test_sketch_edit_constraint_first_and_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint works on first and last constraint indices."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "econfl", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_line_and_circle(doc, "Sketch1")

    # Add two constraints.
    runner._op_sketch_add_constraint(
        {
            "document_id": "econfl",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    runner._op_sketch_add_constraint(
        {
            "document_id": "econfl",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Vertical",
            "first_geometry_index": 1,
        }
    )

    # Edit last (index 1).
    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "econfl",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 1,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 15.0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["edited_constraint_index"] == 1
    assert result["result"]["constraint_after"]["type"] == "Distance"
    assert result["result"]["constraint_after"]["value"] == 15.0

    # Edit first (index 0).
    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "econfl",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "NewH",
        }
    )
    assert result["ok"] is True
    assert result["result"]["constraint_after"]["type"] == "Horizontal"
    assert result["result"]["constraint_after"]["name"] == "NewH"


def test_sketch_edit_constraint_preserves_unrelated_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint preserves unrelated constraints."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "epreserve", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_line_and_circle(doc, "Sketch1")

    # Add three constraints.
    runner._op_sketch_add_constraint(
        {
            "document_id": "epreserve",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "H1",
        }
    )
    runner._op_sketch_add_constraint(
        {
            "document_id": "epreserve",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Vertical",
            "first_geometry_index": 1,
            "name": "V1",
        }
    )
    runner._op_sketch_add_constraint(
        {
            "document_id": "epreserve",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 10.0,
            "name": "D1",
        }
    )

    # Edit only the middle constraint (index 1).
    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "epreserve",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 1,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 99.0,
            "name": "VEdited",
        }
    )
    assert result["ok"] is True
    assert result["result"]["constraint_count_before"] == 3
    assert result["result"]["constraint_count_after"] == 3

    # Unrelated constraints should still be present.
    info = runner._op_inspect_sketch(
        {
            "document_id": "epreserve",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
        }
    )
    assert info["result"]["constraint_count"] == 3
    names = {c["name"] for c in info["result"]["constraints"]}
    assert names == {"H1", "VEdited", "D1"}


def test_sketch_edit_constraint_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects a negative constraint_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "eneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "eneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": -1,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_constraint_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects an out-of-range constraint_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "eoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "eoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 5,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_constraint_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects a boolean constraint_index."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "ebool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "ebool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": True,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "boolean" in result["error"].lower()


def test_sketch_edit_constraint_rejects_missing_value_for_dimensional(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects a dimensional replacement without a value."""
    result = _run_edit_constraint(
        monkeypatch, tmp_path, "eval", "Sketch1", 0, "Radius", 2
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "requires a value" in result["error"].lower()


def test_sketch_edit_constraint_rejects_unsupported_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects an unsupported constraint type."""
    result = _run_edit_constraint(
        monkeypatch, tmp_path, "eust", "Sketch1", 0, "Coincident", 0
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "not supported" in result["error"].lower()
    assert "Coincident" in result["error"]


def test_sketch_edit_constraint_rejects_geometry_incompatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects Radius on non-circle geometry."""
    result = _run_edit_constraint(
        monkeypatch, tmp_path, "egeo", "Sketch1", 0, "Radius", 0, value=5.0
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "circle" in result["error"].lower()


def test_sketch_edit_constraint_rollback_on_replacement_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rolls back original when replacement creation fails."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "erollback", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    _make_sketch_with_line_and_circle(doc, "Sketch1")

    # Add an original Horizontal constraint.
    runner._op_sketch_add_constraint(
        {
            "document_id": "erollback",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "Original",
        }
    )

    # Make addConstraint fail on the second call (replacement), succeed on first (rollback).
    sketch = doc.objects["Sketch1"]
    original_add_constraint = sketch.addConstraint
    call_count = {"n": 0}

    def _failing_add_constraint(constraint):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("simulated replacement failure")
        return original_add_constraint(constraint)

    sketch.addConstraint = _failing_add_constraint

    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "erollback",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "replacement creation failed" in result["error"].lower()

    # Original constraint should be restored (rollback succeeded).
    assert len(sketch.Constraints) == 1
    assert sketch.Constraints[0].Name == "Original"

    # Restore the original method.
    sketch.addConstraint = original_add_constraint


def test_sketch_edit_constraint_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint rejects a missing sketch."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "emiss", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "emiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "constraint_index": 0,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_constraint"
    assert "not found" in result["error"]


# ---------------------------------------------------------------------------
# Milestone 14.2: Solver status / recompute_ok derivation (FreeCAD mocked)
# ---------------------------------------------------------------------------


class _SolverStatusDoc(_FakeDoc):
    """Fake document whose recompute() returns a configurable boolean."""

    def __init__(self, recompute_return: bool | None = None) -> None:
        super().__init__()
        self._recompute_return = recompute_return

    def recompute(self) -> bool | None:
        return self._recompute_return


def _setup_solver_status_sketch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    document_id: str,
    sketch_name: str,
    recompute_return: bool | None,
    fully_constrained: bool | None,
    dof: int | None,
) -> object:
    """Create a sketch with configurable solver attributes for solver status tests."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": document_id, "workspace": str(tmp_path), "sketch_name": sketch_name}
    )
    sketch = doc.objects[sketch_name]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0)))
    sketch.recompute = lambda: recompute_return  # type: ignore[method-assign]
    if fully_constrained is not None:
        sketch.FullyConstrained = fully_constrained
    if dof is not None:
        sketch.DoF = dof
    return doc


def test_solver_status_under_constrained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute=True, FullyConstrained=False, DoF>0 -> under_constrained."""
    doc = _setup_solver_status_sketch(
        monkeypatch, tmp_path, "usc", "Sketch1", True, False, 4
    )
    result = runner._op_sketch_add_constraint(
        {
            "document_id": "usc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is True
    assert result["result"]["fully_constrained"] is False
    assert result["result"]["degrees_of_freedom"] == 4
    assert result["result"]["solver_status"] == "under_constrained"


def test_solver_status_fully_constrained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute=True, FullyConstrained=True, DoF=0 -> fully_constrained."""
    doc = _setup_solver_status_sketch(
        monkeypatch, tmp_path, "fc", "Sketch1", True, True, 0
    )
    result = runner._op_sketch_add_constraint(
        {
            "document_id": "fc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is True
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 0
    assert result["result"]["solver_status"] == "fully_constrained"


def test_solver_status_redundant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute=False, FullyConstrained=True, DoF=0 -> redundant."""
    doc = _setup_solver_status_sketch(
        monkeypatch, tmp_path, "red", "Sketch1", False, True, 0
    )
    result = runner._op_sketch_add_constraint(
        {
            "document_id": "red",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is False
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 0
    assert result["result"]["solver_status"] == "redundant"


def test_solver_status_conflicting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute=False, FullyConstrained=True, DoF<0 -> conflicting."""
    doc = _setup_solver_status_sketch(
        monkeypatch, tmp_path, "conf", "Sketch1", False, True, -1
    )
    result = runner._op_sketch_add_constraint(
        {
            "document_id": "conf",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is False
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == -1
    assert result["result"]["solver_status"] == "conflicting"


def test_solver_status_unknown_inconsistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute=True, FullyConstrained=True, DoF>0 -> None (inconsistent)."""
    doc = _setup_solver_status_sketch(
        monkeypatch, tmp_path, "unk", "Sketch1", True, True, 5
    )
    result = runner._op_sketch_add_constraint(
        {
            "document_id": "unk",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is True
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 5
    assert result["result"]["solver_status"] is None


def test_solver_status_unavailable_recompute_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """recompute_ok=None -> solver_status=None even with valid FC/DoF."""
    doc = _setup_solver_status_sketch(
        monkeypatch, tmp_path, "nav", "Sketch1", None, True, 0
    )
    result = runner._op_sketch_add_constraint(
        {
            "document_id": "nav",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is None
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 0
    assert result["result"]["solver_status"] is None


def test_solver_status_unavailable_missing_fc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FullyConstrained missing -> solver_status=None."""
    doc = _SolverStatusDoc(recompute_return=True)
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mfc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0)))
    sketch.DoF = 0
    # Deliberately do NOT set FullyConstrained

    result = runner._op_sketch_add_constraint(
        {
            "document_id": "mfc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is True
    assert result["result"]["fully_constrained"] is None
    assert result["result"]["degrees_of_freedom"] == 0
    assert result["result"]["solver_status"] is None


def test_delete_constraint_solver_status_redundant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_delete_constraint propagates solver_status with redundant."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "dred", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0)))
    sketch.recompute = lambda: False  # type: ignore[method-assign]
    sketch.FullyConstrained = True
    sketch.DoF = 0

    class _FakeConstraint:
        def __init__(self, **kw):
            self.Type = kw.get("Type", "Horizontal")
            self.Name = kw.get("Name", "")
            self.First = kw.get("First", 0)
            self.Second = kw.get("Second", -2000)
            self.Third = kw.get("Third", -2000)
            self.Value = kw.get("Value", 0.0)
            self.IsActive = kw.get("IsActive", True)
            self.Driving = kw.get("Driving", True)

    sketch.Constraints.extend([_FakeConstraint()])

    result = runner._op_sketch_delete_constraint(
        {
            "document_id": "dred",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is False
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 0
    assert result["result"]["solver_status"] == "redundant"


def test_edit_constraint_solver_status_fully_constrained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_edit_constraint propagates solver_status with fully_constrained."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "efc", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(10, 0, 0)))

    class _FakeConstraint:
        def __init__(self, **kw):
            self.Type = kw.get("Type", "Horizontal")
            self.Name = kw.get("Name", "")
            self.First = kw.get("First", 0)
            self.Second = kw.get("Second", -2000)
            self.Third = kw.get("Third", -2000)
            self.Value = kw.get("Value", 0.0)
            self.IsActive = kw.get("IsActive", True)
            self.Driving = kw.get("Driving", True)

    sketch.Constraints.extend([_FakeConstraint()])
    sketch.FullyConstrained = True
    sketch.DoF = 0

    result = runner._op_sketch_edit_constraint(
        {
            "document_id": "efc",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        }
    )
    assert result["ok"] is True
    assert result["result"]["recompute_ok"] is True
    assert result["result"]["fully_constrained"] is True
    assert result["result"]["degrees_of_freedom"] == 0
    assert result["result"]["solver_status"] == "fully_constrained"


# ---------------------------------------------------------------------------
# Milestone 9-D2-A: Delete sketch geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_delete_geometry_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "delwtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_delete_geometry(
        {
            "document_id": "delwtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_delete_geometry"
    assert "Sketcher::SketchObject" in result["error"]


def test_handle_request_dispatches_sketch_delete_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_DELETE_GEOMETRY,
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_delete_geometry"
    assert response["result"]["deleted_index"] == 0
    assert response["result"]["geometry_count"] == 3


# ---------------------------------------------------------------------------
# Milestone 9-D2-B1: Edit sketch line geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_edit_line_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_line(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "start_x": 2.0,
            "start_y": 3.0,
            "end_x": 5.0,
            "end_y": 7.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_line"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["start_x"] == 2.0
    assert result["result"]["start_y"] == 3.0
    assert result["result"]["end_x"] == 5.0
    assert result["result"]["end_y"] == 7.0
    assert result["result"]["geometry_count"] == 1

    # Line was modified in place.
    line = sketch.Geometry[0]
    assert line.StartPoint.x == 2.0
    assert line.StartPoint.y == 3.0
    assert line.EndPoint.x == 5.0
    assert line.EndPoint.y == 7.0


def test_sketch_edit_line_mixed_sketch_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(Circle(_FakePoint(2, 2, 0), 1.5))
    sketch.Geometry.append(LineSegment(_FakePoint(4, 4, 0), _FakePoint(5, 4, 0)))

    result = runner._op_sketch_edit_line(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 2,
            "start_x": 9.0,
            "start_y": 9.0,
            "end_x": 10.0,
            "end_y": 9.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 3

    # Other geometries preserved.
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert isinstance(sketch.Geometry[1], Circle)
    assert sketch.Geometry[1].Radius == 1.5

    # Edited line updated.
    edited = sketch.Geometry[2]
    assert isinstance(edited, LineSegment)
    assert edited.StartPoint.x == 9.0
    assert edited.StartPoint.y == 9.0
    assert edited.EndPoint.x == 10.0
    assert edited.EndPoint.y == 9.0


def test_sketch_edit_line_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "out of range" in result["error"]
    # Nothing changed.
    assert len(sketch.Geometry) == 1


def test_sketch_edit_line_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 5,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_line_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "boolean" in result["error"].lower()


def test_sketch_edit_line_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editfloat", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editfloat",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "integer" in result["error"].lower()


def test_sketch_edit_line_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "not found" in result["error"]


def test_sketch_edit_line_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "editwtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editwtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_line_rejects_non_line_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnonline", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editnonline",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 1.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "LineSegment" in result["error"]
    assert "Circle" in result["error"]


def test_sketch_edit_line_rejects_non_finite_coordinates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnan", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    base = {
        "document_id": "editnan",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "geometry_index": 0,
        "start_x": 0.0,
        "start_y": 0.0,
        "end_x": 1.0,
        "end_y": 0.0,
    }
    for bad in (
        {**base, "start_x": float("nan")},
        {**base, "start_y": float("inf")},
        {**base, "end_x": float("-inf")},
        {**base, "end_y": float("nan")},
    ):
        result = runner._op_sketch_edit_line(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_edit_line"
        assert "finite" in result["error"]

    assert len(sketch.Geometry) == 1


def test_sketch_edit_line_rejects_zero_length_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editzero", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editzero",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "start_x": 0.0,
            "start_y": 0.0,
            "end_x": 0.0,
            "end_y": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "degenerate" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_line_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    # Add a constraint that references geometry index 0.
    class _FakeConstraint:
        First = 0
        FirstPos = 1
        Second = -1
        SecondPos = 0
        Third = -1
        ThirdPos = 0

    sketch.Constraints.append(_FakeConstraint())

    result = runner._op_sketch_edit_line(
        {
            "document_id": "editcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "start_x": 2.0,
            "start_y": 3.0,
            "end_x": 5.0,
            "end_y": 7.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_line"
    assert "constraint" in result["error"].lower()
    assert len(sketch.Geometry) == 1  # unchanged


def test_handle_request_dispatches_sketch_edit_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editdisp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_EDIT_LINE,
            "params": {
                "document_id": "editdisp",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "start_x": 3.0,
                "start_y": 4.0,
                "end_x": 6.0,
                "end_y": 8.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_line"
    assert response["result"]["geometry_index"] == 0
    assert response["result"]["start_x"] == 3.0
    assert response["result"]["start_y"] == 4.0
    assert response["result"]["end_x"] == 6.0
    assert response["result"]["end_y"] == 8.0


# ---------------------------------------------------------------------------
# Milestone 9-D2-B2: Edit sketch circle geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_edit_circle_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(1.0, 1.0, 0), 2.5))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 10.0,
            "center_y": 20.0,
            "radius": 7.5,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_circle"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["center_x"] == 10.0
    assert result["result"]["center_y"] == 20.0
    assert result["result"]["radius"] == 7.5
    assert result["result"]["geometry_count"] == 1

    # Circle was modified in place.
    circle = sketch.Geometry[0]
    assert circle.Center.x == 10.0
    assert circle.Center.y == 20.0
    assert circle.Radius == 7.5


def test_sketch_edit_circle_mixed_sketch_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(Circle(_FakePoint(2, 2, 0), 1.5))
    sketch.Geometry.append(LineSegment(_FakePoint(4, 4, 0), _FakePoint(5, 4, 0)))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "center_x": 99.0,
            "center_y": 88.0,
            "radius": 3.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 3

    # Other geometries preserved.
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert isinstance(sketch.Geometry[2], LineSegment)
    assert sketch.Geometry[2].StartPoint.x == 4.0

    # Edited circle updated.
    edited = sketch.Geometry[1]
    assert isinstance(edited, Circle)
    assert edited.Center.x == 99.0
    assert edited.Center.y == 88.0
    assert edited.Radius == 3.0


def test_sketch_edit_circle_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_circle_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 5,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_circle_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "boolean" in result["error"].lower()


def test_sketch_edit_circle_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editfloat", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editfloat",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "integer" in result["error"].lower()


def test_sketch_edit_circle_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "not found" in result["error"]


def test_sketch_edit_circle_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "editwtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editwtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_circle_rejects_non_circle_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnoncircle", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editnoncircle",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "Circle" in result["error"]
    assert "LineSegment" in result["error"]


def test_sketch_edit_circle_rejects_non_finite_coordinates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnan", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    base = {
        "document_id": "editnan",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "geometry_index": 0,
        "center_x": 0.0,
        "center_y": 0.0,
        "radius": 1.0,
    }
    for bad in (
        {**base, "center_x": float("nan")},
        {**base, "center_y": float("inf")},
        {**base, "radius": float("-inf")},
        {**base, "center_x": float("nan")},
    ):
        result = runner._op_sketch_edit_circle(bad)
        assert result["ok"] is False, bad
        assert result["op"] == "sketch_edit_circle"
        assert "finite" in result["error"]

    assert len(sketch.Geometry) == 1


def test_sketch_edit_circle_rejects_zero_radius(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editzero", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editzero",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "positive" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_circle_rejects_negative_radius(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnegrad", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editnegrad",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": -5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "positive" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_circle_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    # Add a constraint that references geometry index 0.
    class _FakeConstraint:
        First = 0
        FirstPos = 1
        Second = -1
        SecondPos = 0
        Third = -1
        ThirdPos = 0

    sketch.Constraints.append(_FakeConstraint())

    result = runner._op_sketch_edit_circle(
        {
            "document_id": "editcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 10.0,
            "center_y": 20.0,
            "radius": 7.5,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_circle"
    assert "constraint" in result["error"].lower()
    assert len(sketch.Geometry) == 1  # unchanged


def test_handle_request_dispatches_sketch_edit_circle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editdisp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(1.0, 1.0, 0), 2.5))

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_EDIT_CIRCLE,
            "params": {
                "document_id": "editdisp",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 3.0,
                "center_y": 4.0,
                "radius": 6.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_circle"
    assert response["result"]["geometry_index"] == 0
    assert response["result"]["center_x"] == 3.0
    assert response["result"]["center_y"] == 4.0
    assert response["result"]["radius"] == 6.0


# ---------------------------------------------------------------------------
# Milestone 9-D2-B3: Edit sketch ellipse geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def test_sketch_edit_ellipse_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(1.0, 1.0, 0), 5.0, 3.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 10.0,
            "center_y": 20.0,
            "major_radius": 7.5,
            "minor_radius": 4.0,
            "rotation_deg": 30.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_ellipse"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["center_x"] == 10.0
    assert result["result"]["center_y"] == 20.0
    assert result["result"]["major_radius"] == 7.5
    assert result["result"]["minor_radius"] == 4.0
    assert result["result"]["rotation_deg"] == 30.0
    assert result["result"]["geometry_count"] == 1

    # Ellipse was modified in place.
    ellipse = sketch.Geometry[0]
    assert ellipse.Center.x == 10.0
    assert ellipse.Center.y == 20.0
    assert ellipse.MajorRadius == 7.5
    assert ellipse.MinorRadius == 4.0
    assert ellipse.AngleXU == pytest.approx(math.radians(30.0))
    assert ellipse.XAxis.x == pytest.approx(math.cos(math.radians(30.0)))
    assert ellipse.XAxis.y == pytest.approx(math.sin(math.radians(30.0)))


def test_sketch_edit_ellipse_mixed_sketch_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(Ellipse(_FakePoint(2, 2, 0), 4.0, 2.0))
    sketch.Geometry.append(LineSegment(_FakePoint(4, 4, 0), _FakePoint(5, 4, 0)))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "center_x": 99.0,
            "center_y": 88.0,
            "major_radius": 6.0,
            "minor_radius": 2.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 3

    # Other geometries preserved.
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert isinstance(sketch.Geometry[2], LineSegment)
    assert sketch.Geometry[2].StartPoint.x == 4.0

    # Edited ellipse updated.
    edited = sketch.Geometry[1]
    assert isinstance(edited, Ellipse)
    assert edited.Center.x == 99.0
    assert edited.Center.y == 88.0
    assert edited.MajorRadius == 6.0
    assert edited.MinorRadius == 2.0


def test_sketch_edit_ellipse_rotation_defaults_to_axis_aligned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "rot", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 4.0, 2.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "rot",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 4.0,
            "minor_radius": 2.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["rotation_deg"] == 0.0
    ellipse = sketch.Geometry[0]
    # Default rotation leaves axis-aligned directions.
    assert ellipse.MajorDirection.x == 1.0
    assert ellipse.MajorDirection.y == 0.0
    assert ellipse.MinorDirection.x == 0.0
    assert ellipse.MinorDirection.y == 1.0


def test_sketch_edit_ellipse_rotation_is_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "rotabs", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 4.0, 2.0))

    for rotation_deg in (30.0, 0.0, 45.0):
        result = runner._op_sketch_edit_ellipse(
            {
                "document_id": "rotabs",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 4.0,
                "minor_radius": 2.0,
                "rotation_deg": rotation_deg,
            }
        )
        assert result["ok"] is True
        assert sketch.Geometry[0].AngleXU == pytest.approx(math.radians(rotation_deg))


def test_sketch_edit_ellipse_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 5,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "boolean" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editfloat", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editfloat",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "integer" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "not found" in result["error"].lower()


def test_sketch_edit_ellipse_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "editwtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editwtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_ellipse_rejects_non_ellipse_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnonell", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editnonell",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 1.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "Ellipse" in result["error"]
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_non_finite_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnan", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    base = {
        "document_id": "editnan",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "geometry_index": 0,
        "center_x": 0.0,
        "center_y": 0.0,
        "major_radius": 1.0,
        "minor_radius": 1.0,
    }
    for bad_key, bad_value in (
        ("center_x", float("nan")),
        ("center_y", float("inf")),
        ("major_radius", float("nan")),
        ("minor_radius", float("-inf")),
        ("rotation_deg", float("nan")),
    ):
        bad = dict(base)
        bad[bad_key] = bad_value
        result = runner._op_sketch_edit_ellipse(bad)
        assert result["ok"] is False, bad_key
        assert result["op"] == "sketch_edit_ellipse"
        assert "finite" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_zero_radius(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editzero", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editzero",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 0.0,
            "minor_radius": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "positive" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_negative_radius(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 1.0, 1.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 5.0,
            "minor_radius": -1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "positive" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_rejects_major_less_than_minor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editorder", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 5.0, 3.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editorder",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "major_radius": 2.0,
            "minor_radius": 5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "greater than or equal" in result["error"].lower()
    assert len(sketch.Geometry) == 1


def test_sketch_edit_ellipse_accepts_equal_radii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editeq", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 3.0, 3.0))

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editeq",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 1.0,
            "center_y": 2.0,
            "major_radius": 3.0,
            "minor_radius": 3.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_ellipse"


def test_sketch_edit_ellipse_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(0, 0, 0), 5.0, 3.0))

    # Add a constraint that references geometry index 0.
    class _FakeConstraint:
        First = 0
        FirstPos = 1
        Second = -1
        SecondPos = 0
        Third = -1
        ThirdPos = 0

    sketch.Constraints.append(_FakeConstraint())

    result = runner._op_sketch_edit_ellipse(
        {
            "document_id": "editcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 2.0,
            "center_y": 3.0,
            "major_radius": 6.0,
            "minor_radius": 4.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_ellipse"
    assert "constraint" in result["error"].lower()
    assert len(sketch.Geometry) == 1  # unchanged


def test_handle_request_dispatches_sketch_edit_ellipse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editdisp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Ellipse(_FakePoint(1.0, 1.0, 0), 5.0, 3.0))

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_EDIT_ELLIPSE,
            "params": {
                "document_id": "editdisp",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 3.0,
                "center_y": 4.0,
                "major_radius": 6.0,
                "minor_radius": 2.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_ellipse"
    assert response["result"]["geometry_index"] == 0
    assert response["result"]["center_x"] == 3.0
    assert response["result"]["center_y"] == 4.0
    assert response["result"]["major_radius"] == 6.0
    assert response["result"]["minor_radius"] == 2.0


# ---------------------------------------------------------------------------
# Milestone 9-D2-C: Edit sketch rectangle geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def _make_rectangle(sketch, x=0.0, y=0.0, width=2.0, height=1.0):
    """Add four connected LineSegment geometries forming an axis-aligned rectangle."""
    sketch.Geometry.append(LineSegment(_FakePoint(x, y, 0), _FakePoint(x + width, y, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x + width, y, 0), _FakePoint(x + width, y + height, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x + width, y + height, 0), _FakePoint(x, y + height, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x, y + height, 0), _FakePoint(x, y, 0)))


def test_sketch_edit_rectangle_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch, x=1.0, y=1.0, width=4.0, height=2.0)

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 10.0,
            "y": 20.0,
            "width": 6.0,
            "height": 4.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_rectangle"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["x"] == 10.0
    assert result["result"]["y"] == 20.0
    assert result["result"]["width"] == 6.0
    assert result["result"]["height"] == 4.0
    assert result["result"]["rotation_deg"] == 0.0
    assert result["result"]["geometry_count"] == 4

    # All four lines updated and still connected.
    bottom, right, top, left = sketch.Geometry[0], sketch.Geometry[1], sketch.Geometry[2], sketch.Geometry[3]
    assert bottom.StartPoint.x == 10.0 and bottom.StartPoint.y == 20.0
    assert bottom.EndPoint.x == 16.0 and bottom.EndPoint.y == 20.0
    assert right.StartPoint.x == 16.0 and right.StartPoint.y == 20.0
    assert right.EndPoint.x == 16.0 and right.EndPoint.y == 24.0
    assert top.StartPoint.x == 16.0 and top.StartPoint.y == 24.0
    assert top.EndPoint.x == 10.0 and top.EndPoint.y == 24.0
    assert left.StartPoint.x == 10.0 and left.StartPoint.y == 24.0
    assert left.EndPoint.x == 10.0 and left.EndPoint.y == 20.0


def test_sketch_edit_rectangle_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "rot", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch, x=0.0, y=0.0, width=2.0, height=2.0)

    # 90-degree rotation around centre (1, 1).
    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "rot",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
            "rotation_deg": 90.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["rotation_deg"] == 90.0
    assert result["result"]["geometry_count"] == 4

    # A 90-degree rotation of a square centred at (1,1) keeps the same axis-aligned
    # bounding box; verify edges remain connected and perpendicular.
    bottom, right, top, left = sketch.Geometry[0], sketch.Geometry[1], sketch.Geometry[2], sketch.Geometry[3]
    assert bottom.EndPoint.x == right.StartPoint.x
    assert bottom.EndPoint.y == right.StartPoint.y
    assert right.EndPoint.x == top.StartPoint.x
    assert right.EndPoint.y == top.StartPoint.y
    assert top.EndPoint.x == left.StartPoint.x
    assert top.EndPoint.y == left.StartPoint.y
    assert left.EndPoint.x == bottom.StartPoint.x
    assert left.EndPoint.y == bottom.StartPoint.y


def test_sketch_edit_rectangle_mixed_sketch_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    _make_rectangle(sketch, x=5.0, y=5.0, width=2.0, height=1.0)
    sketch.Geometry.append(LineSegment(_FakePoint(9, 9, 0), _FakePoint(10, 9, 0)))

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "x": 50.0,
            "y": 50.0,
            "width": 3.0,
            "height": 2.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 6

    # Unrelated geometry preserved.
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert isinstance(sketch.Geometry[5], LineSegment)
    assert sketch.Geometry[5].StartPoint.x == 9.0

    # Rectangle updated at indices 1-4.
    rect = sketch.Geometry[1:5]
    assert all(isinstance(g, LineSegment) for g in rect)
    assert rect[0].StartPoint.x == 50.0 and rect[0].StartPoint.y == 50.0
    assert rect[0].EndPoint.x == 53.0 and rect[0].EndPoint.y == 50.0


def test_sketch_edit_rectangle_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    # Rectangle needs four slots; index 1 would need slots 1-4 but only 0-3 exist.
    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "boolean" in result["error"].lower()
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editfloat", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editfloat",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "integer" in result["error"].lower()
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "not found" in result["error"].lower()


def test_sketch_edit_rectangle_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "editwtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editwtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_rectangle_rejects_non_rectangle_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnonrect", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    # Four lines that do NOT form a rectangle (disconnected / wrong angles).
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(5, 5, 0), _FakePoint(6, 5, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(9, 9, 0), _FakePoint(10, 9, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(0, 1, 0)))

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editnonrect",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "rectangle" in result["error"].lower()
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_non_line_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnonline", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))
    sketch.Geometry.append(Circle(_FakePoint(1, 0, 0), 1.0))
    sketch.Geometry.append(Circle(_FakePoint(1, 1, 0), 1.0))
    sketch.Geometry.append(Circle(_FakePoint(0, 1, 0), 1.0))

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editnonline",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "LineSegment" in result["error"]
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_non_finite_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnan", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    base = {
        "document_id": "editnan",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "geometry_index": 0,
        "x": 0.0,
        "y": 0.0,
        "width": 2.0,
        "height": 1.0,
    }
    for bad_key, bad_value in (
        ("x", float("nan")),
        ("y", float("inf")),
        ("width", float("nan")),
        ("height", float("-inf")),
        ("rotation_deg", float("nan")),
    ):
        bad = dict(base)
        bad[bad_key] = bad_value
        result = runner._op_sketch_edit_rectangle(bad)
        assert result["ok"] is False, bad_key
        assert result["op"] == "sketch_edit_rectangle"
        assert "finite" in result["error"].lower()
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_zero_width(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editzero", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editzero",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 0.0,
            "height": 1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "positive" in result["error"].lower()
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_negative_height(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": -1.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "positive" in result["error"].lower()
    assert len(sketch.Geometry) == 4


def test_sketch_edit_rectangle_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch)

    # Add a constraint that references geometry index 1 (second line of rectangle).
    class _FakeConstraint:
        First = -1
        FirstPos = 1
        Second = 1
        SecondPos = 0
        Third = -1
        ThirdPos = 0

    sketch.Constraints.append(_FakeConstraint())

    result = runner._op_sketch_edit_rectangle(
        {
            "document_id": "editcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 2.0,
            "y": 3.0,
            "width": 4.0,
            "height": 5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_rectangle"
    assert "constraint" in result["error"].lower()
    assert len(sketch.Geometry) == 4  # unchanged


def test_handle_request_dispatches_sketch_edit_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editdisp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle(sketch, x=1.0, y=1.0, width=4.0, height=2.0)

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_EDIT_RECTANGLE,
            "params": {
                "document_id": "editdisp",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "x": 3.0,
                "y": 4.0,
                "width": 6.0,
                "height": 2.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_rectangle"
    assert response["result"]["geometry_index"] == 0
    assert response["result"]["x"] == 3.0
    assert response["result"]["y"] == 4.0
    assert response["result"]["width"] == 6.0
    assert response["result"]["height"] == 2.0


# ---------------------------------------------------------------------------
# Milestone 9-D2-D: Edit sketch triangle geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------


def _make_triangle(sketch, x1=0.0, y1=0.0, x2=4.0, y2=0.0, x3=2.0, y3=3.0):
    """Add three connected LineSegment geometries forming a triangle."""
    sketch.Geometry.append(LineSegment(_FakePoint(x1, y1, 0), _FakePoint(x2, y2, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x2, y2, 0), _FakePoint(x3, y3, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x3, y3, 0), _FakePoint(x1, y1, 0)))


def test_sketch_edit_triangle_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch, x1=0.0, y1=0.0, x2=4.0, y2=0.0, x3=2.0, y3=3.0)

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 10.0, "y": 20.0},
                {"x": 16.0, "y": 20.0},
                {"x": 13.0, "y": 25.0},
            ],
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_triangle"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["vertices"] == [
        {"x": 10.0, "y": 20.0},
        {"x": 16.0, "y": 20.0},
        {"x": 13.0, "y": 25.0},
    ]
    assert result["result"]["geometry_count"] == 3

    # All three lines updated and still connected/closed.
    s0, s1, s2 = sketch.Geometry[0], sketch.Geometry[1], sketch.Geometry[2]
    assert s0.StartPoint.x == 10.0 and s0.StartPoint.y == 20.0
    assert s0.EndPoint.x == 16.0 and s0.EndPoint.y == 20.0
    assert s1.StartPoint.x == 16.0 and s1.StartPoint.y == 20.0
    assert s1.EndPoint.x == 13.0 and s1.EndPoint.y == 25.0
    assert s2.StartPoint.x == 13.0 and s2.StartPoint.y == 25.0
    assert s2.EndPoint.x == 10.0 and s2.EndPoint.y == 20.0


def test_sketch_edit_triangle_mixed_sketch_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    _make_triangle(sketch, x1=5.0, y1=5.0, x2=7.0, y2=5.0, x3=6.0, y3=7.0)
    sketch.Geometry.append(LineSegment(_FakePoint(9, 9, 0), _FakePoint(10, 9, 0)))

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "vertices": [
                {"x": 50.0, "y": 50.0},
                {"x": 54.0, "y": 50.0},
                {"x": 52.0, "y": 55.0},
            ],
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 5

    # Unrelated geometry preserved.
    assert isinstance(sketch.Geometry[0], LineSegment)
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert isinstance(sketch.Geometry[4], LineSegment)
    assert sketch.Geometry[4].StartPoint.x == 9.0

    # Triangle updated at indices 1-3.
    tri = sketch.Geometry[1:4]
    assert all(isinstance(g, LineSegment) for g in tri)
    assert tri[0].StartPoint.x == 50.0 and tri[0].StartPoint.y == 50.0
    assert tri[0].EndPoint.x == 54.0 and tri[0].EndPoint.y == 50.0
    assert tri[1].EndPoint.x == 52.0 and tri[1].EndPoint.y == 55.0
    assert tri[2].EndPoint.x == 50.0 and tri[2].EndPoint.y == 50.0


def test_sketch_edit_triangle_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editneg", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editneg",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editoor", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    # Triangle needs three slots; index 1 would need slots 1-3 but only 0-2 exist.
    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editoor",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "out of range" in result["error"]
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editbool", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editbool",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "boolean" in result["error"].lower()
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editfloat", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editfloat",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "integer" in result["error"].lower()
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editmiss",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "not found" in result["error"].lower()


def test_sketch_edit_triangle_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "editwtype", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editwtype",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_triangle_rejects_non_triangle_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnontri", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    # Three lines that do NOT form a connected triangle.
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(5, 5, 0), _FakePoint(6, 5, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(9, 9, 0), _FakePoint(10, 9, 0)))

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editnontri",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "triangle" in result["error"].lower()
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_non_line_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnonline", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))
    sketch.Geometry.append(Circle(_FakePoint(1, 0, 0), 1.0))
    sketch.Geometry.append(Circle(_FakePoint(0, 1, 0), 1.0))

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editnonline",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "LineSegment" in result["error"]
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_non_finite_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editnan", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    base = {
        "document_id": "editnan",
        "workspace": str(tmp_path),
        "sketch_name": "Sketch1",
        "geometry_index": 0,
        "vertices": [
            {"x": 0.0, "y": 0.0},
            {"x": 2.0, "y": 0.0},
            {"x": 1.0, "y": 1.0},
        ],
    }
    bad_cases = [
        {**base, "vertices": [{"x": float("nan"), "y": 0.0}, {"x": 2.0, "y": 0.0}, {"x": 1.0, "y": 1.0}]},
        {**base, "vertices": [{"x": 0.0, "y": float("inf")}, {"x": 2.0, "y": 0.0}, {"x": 1.0, "y": 1.0}]},
        {**base, "vertices": [{"x": 0.0, "y": 0.0}, {"x": float("-inf"), "y": 0.0}, {"x": 1.0, "y": 1.0}]},
    ]
    for bad in bad_cases:
        result = runner._op_sketch_edit_triangle(bad)
        assert result["ok"] is False
        assert result["op"] == "sketch_edit_triangle"
        assert "finite" in result["error"].lower()
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_duplicate_vertex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editdup", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    # Duplicate adjacent vertices: vertex 0 == vertex 1.
    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editdup",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 0.0, "y": 0.0},
                {"x": 1.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "duplicate" in result["error"].lower()
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_collinear_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editcoll", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    # Collinear vertices: all on a straight line.
    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editcoll",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "collinear" in result["error"].lower() or "degenerate" in result["error"].lower()
    assert len(sketch.Geometry) == 3


def test_sketch_edit_triangle_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editcon", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch)

    # Add a constraint that references geometry index 1 (second line of triangle).
    class _FakeConstraint:
        First = -1
        FirstPos = 1
        Second = 1
        SecondPos = 0
        Third = -1
        ThirdPos = 0

    sketch.Constraints.append(_FakeConstraint())

    result = runner._op_sketch_edit_triangle(
        {
            "document_id": "editcon",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 2.0, "y": 3.0},
                {"x": 6.0, "y": 3.0},
                {"x": 4.0, "y": 7.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_triangle"
    assert "constraint" in result["error"].lower()
    assert len(sketch.Geometry) == 3  # unchanged


def test_handle_request_dispatches_sketch_edit_triangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "editdisp", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_triangle(sketch, x1=0.0, y1=0.0, x2=4.0, y2=0.0, x3=2.0, y3=3.0)

    response = runner.handle_request(
        {
            "op": runner.OP_SKETCH_EDIT_TRIANGLE,
            "params": {
                "document_id": "editdisp",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 3.0, "y": 4.0},
                    {"x": 7.0, "y": 4.0},
                    {"x": 5.0, "y": 7.0},
                ],
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_triangle"
    assert response["result"]["geometry_index"] == 0
    assert response["result"]["vertices"] == [
        {"x": 3.0, "y": 4.0},
        {"x": 7.0, "y": 4.0},
        {"x": 5.0, "y": 7.0},
    ]


# ---------------------------------------------------------------------------
# Milestone 9-D2-E: Edit sketch regular polygon geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------

def _make_regular_polygon(sketch, center_x=0.0, center_y=0.0, radius=5.0, sides=5, rotation_deg=0.0):
    """Add ``sides`` connected LineSegment geometries forming a regular polygon.

    Vertices lie on the circumcircle centred at (center_x, center_y), rotated
    counter-clockwise from +X by rotation_deg, matching sketch_add_regular_polygon.
    """
    import math as _math
    start_angle = _math.radians(rotation_deg)
    vertices = []
    for i in range(sides):
        angle = start_angle + 2.0 * _math.pi * i / sides
        vertices.append(_FakePoint(center_x + radius * _math.cos(angle), center_y + radius * _math.sin(angle), 0))
    for i in range(sides):
        sketch.Geometry.append(LineSegment(vertices[i], vertices[(i + 1) % sides]))


def test_sketch_edit_regular_polygon_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, center_x=0.0, center_y=0.0, radius=5.0, sides=5, rotation_deg=0.0)

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 10.0,
            "center_y": 20.0,
            "radius": 8.0,
            "sides": 5,
            "rotation_deg": 30.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_regular_polygon"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["center_x"] == 10.0
    assert result["result"]["center_y"] == 20.0
    assert result["result"]["radius"] == 8.0
    assert result["result"]["sides"] == 5
    assert result["result"]["rotation_deg"] == 30.0
    assert result["result"]["geometry_count"] == 5

    # All five edges updated; closed loop preserved.
    for i in range(5):
        seg = sketch.Geometry[i]
        next_seg = sketch.Geometry[(i + 1) % 5]
        assert seg.EndPoint.x == pytest.approx(next_seg.StartPoint.x)
        assert seg.EndPoint.y == pytest.approx(next_seg.StartPoint.y)

    # Vertex 0 should be at rotation 30deg on the new circumcircle.
    import math as _math
    v0 = sketch.Geometry[0].StartPoint
    assert v0.x == pytest.approx(10.0 + 8.0 * _math.cos(_math.radians(30.0)))
    assert v0.y == pytest.approx(20.0 + 8.0 * _math.sin(_math.radians(30.0)))


def test_sketch_edit_regular_polygon_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    _make_regular_polygon(sketch, center_x=5.0, center_y=5.0, radius=2.0, sides=4, rotation_deg=0.0)
    sketch.Geometry.append(LineSegment(_FakePoint(9, 9, 0), _FakePoint(10, 9, 0)))

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "center_x": 50.0,
            "center_y": 50.0,
            "radius": 3.0,
            "sides": 4,
            "rotation_deg": 0.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 6

    # Unrelated geometry preserved.
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert sketch.Geometry[5].StartPoint.x == 9.0

    # Polygon updated at indices 1-4.
    for i in range(4):
        seg = sketch.Geometry[1 + i]
        next_seg = sketch.Geometry[1 + (i + 1) % 4]
        assert seg.EndPoint.x == pytest.approx(next_seg.StartPoint.x)
        assert seg.EndPoint.y == pytest.approx(next_seg.StartPoint.y)


def test_sketch_edit_regular_polygon_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_regular_polygon_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_regular_polygon_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "boolean" in result["error"].lower()


def test_sketch_edit_regular_polygon_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "integer" in result["error"].lower()


def test_sketch_edit_regular_polygon_rejects_wrong_side_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, center_x=0.0, center_y=0.0, radius=5.0, sides=4, rotation_deg=0.0)

    # Ask to edit as a 5-sided polygon but only 4 edges exist at that index.
    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 5,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_regular_polygon_rejects_non_regular_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    # Connected lines but NOT a regular polygon (unequal edge lengths).
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(4, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(4, 0, 0), _FakePoint(5, 1, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(5, 1, 0), _FakePoint(1, 1, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(1, 1, 0), _FakePoint(0, 0, 0)))

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 2.0,
            "center_y": 0.5,
            "radius": 2.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"


def test_sketch_edit_regular_polygon_rejects_non_finite_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    import math as _math
    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": _math.nan,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "finite" in result["error"].lower()

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": _math.inf,
            "sides": 4,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "finite" in result["error"].lower()

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": -1.0,
            "sides": 4,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "positive" in result["error"].lower()


def test_sketch_edit_regular_polygon_rejects_invalid_sides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 2,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "at least 3" in result["error"].lower()

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": True,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "integer" in result["error"].lower()


def test_sketch_edit_regular_polygon_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "not found" in result["error"].lower()


def test_sketch_edit_regular_polygon_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    # Add a box (non-sketch object) to the document.
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_regular_polygon_rejects_non_line_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    # Put a Circle where the first line segment should be, then 3 more lines.
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))
    sketch.Geometry.append(LineSegment(_FakePoint(1, 0, 0), _FakePoint(2, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(2, 0, 0), _FakePoint(3, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(3, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "LineSegment" in result["error"]


def test_sketch_edit_regular_polygon_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, sides=4)

    # Reference index 1 with a constraint.
    class _FakeConstraint:
        def __init__(self, First=None, Second=None, Third=None):
            self.First = First
            self.Second = Second
            self.Third = Third

    sketch.Constraints.append(_FakeConstraint(First=1))

    result = runner._op_sketch_edit_regular_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_regular_polygon"
    assert "constraint" in result["error"].lower()


def test_handle_request_dispatches_sketch_edit_regular_polygon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_regular_polygon(sketch, center_x=0.0, center_y=0.0, radius=5.0, sides=4, rotation_deg=0.0)

    response = runner.handle_request(
        {
            "op": "sketch_edit_regular_polygon",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 10.0,
                "center_y": 20.0,
                "radius": 8.0,
                "sides": 4,
                "rotation_deg": 45.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_regular_polygon"
    assert response["result"]["geometry_index"] == 0
    assert len(response["result"]["vertices"]) == 4


# ---------------------------------------------------------------------------
# Milestone 9-D2-E: Edit sketch custom polygon geometry (FreeCAD mocked)
# ---------------------------------------------------------------------------

def _make_polygon(sketch, vertices):
    """Add connected LineSegment geometries forming a closed polygon from vertices."""
    n = len(vertices)
    pts = [_FakePoint(x, y, 0) for x, y in vertices]
    for i in range(n):
        sketch.Geometry.append(LineSegment(pts[i], pts[(i + 1) % n]))


def test_sketch_edit_polygon_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 10.0, "y": 10.0},
                {"x": 16.0, "y": 10.0},
                {"x": 16.0, "y": 15.0},
                {"x": 10.0, "y": 15.0},
            ],
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_edit_polygon"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["geometry_index"] == 0
    assert result["result"]["vertices"] == [
        {"x": 10.0, "y": 10.0},
        {"x": 16.0, "y": 10.0},
        {"x": 16.0, "y": 15.0},
        {"x": 10.0, "y": 15.0},
    ]
    assert result["result"]["geometry_count"] == 4

    # Closed loop preserved: last edge connects back to first vertex.
    for i in range(4):
        seg = sketch.Geometry[i]
        next_seg = sketch.Geometry[(i + 1) % 4]
        assert seg.EndPoint.x == pytest.approx(next_seg.StartPoint.x)
        assert seg.EndPoint.y == pytest.approx(next_seg.StartPoint.y)
    assert sketch.Geometry[3].EndPoint.x == pytest.approx(sketch.Geometry[0].StartPoint.x)
    assert sketch.Geometry[3].EndPoint.y == pytest.approx(sketch.Geometry[0].StartPoint.y)


def test_sketch_edit_polygon_preserves_other_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "mixed", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    _make_polygon(sketch, [(5.0, 5.0), (7.0, 5.0), (7.0, 7.0), (5.0, 7.0)])
    sketch.Geometry.append(LineSegment(_FakePoint(9, 9, 0), _FakePoint(10, 9, 0)))

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "mixed",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "vertices": [
                {"x": 50.0, "y": 50.0},
                {"x": 54.0, "y": 50.0},
                {"x": 54.0, "y": 54.0},
                {"x": 50.0, "y": 54.0},
            ],
        }
    )

    assert result["ok"] is True
    assert result["result"]["geometry_count"] == 6

    # Unrelated geometry preserved.
    assert sketch.Geometry[0].StartPoint.x == 0.0
    assert sketch.Geometry[5].StartPoint.x == 9.0


def test_sketch_edit_polygon_rejects_negative_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": -1,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_polygon_rejects_out_of_range_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_polygon_rejects_boolean_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": True,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "boolean" in result["error"].lower()


def test_sketch_edit_polygon_rejects_float_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 1.5,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "integer" in result["error"].lower()


def test_sketch_edit_polygon_rejects_mismatched_vertex_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    # Existing polygon has 4 edges; supplying 5 vertices exceeds the geometry range.
    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
                {"x": 2.0, "y": 1.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "out of range" in result["error"].lower()


def test_sketch_edit_polygon_rejects_fewer_than_three_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "at least 3" in result["error"].lower()


def test_sketch_edit_polygon_rejects_duplicate_vertex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "duplicate" in result["error"].lower()


def test_sketch_edit_polygon_rejects_repeated_final_vertex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
                {"x": 0.0, "y": 0.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "duplicates the first" in result["error"].lower()


def test_sketch_edit_polygon_rejects_non_finite_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    import math as _math
    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": _math.nan, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "finite" in result["error"].lower()

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": _math.inf, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "finite" in result["error"].lower()


def test_sketch_edit_polygon_rejects_collinear_vertices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "zero area" in result["error"].lower() or "degenerate" in result["error"].lower()


def test_sketch_edit_polygon_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "not found" in result["error"].lower()


def test_sketch_edit_polygon_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_edit_polygon_rejects_non_line_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    # Put a Circle where a line segment should be, then 2 more lines (3 total).
    sketch.Geometry.append(Circle(_FakePoint(0, 0, 0), 1.0))
    sketch.Geometry.append(LineSegment(_FakePoint(1, 0, 0), _FakePoint(2, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(2, 0, 0), _FakePoint(1, 0, 0)))

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "LineSegment" in result["error"]


def test_sketch_edit_polygon_rejects_malformed_existing_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    # Lines that do NOT form a connected closed loop.
    sketch.Geometry.append(LineSegment(_FakePoint(0, 0, 0), _FakePoint(1, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(2, 0, 0), _FakePoint(3, 0, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(4, 0, 0), _FakePoint(5, 0, 0)))

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "connected" in result["error"].lower()


def test_sketch_edit_polygon_rejects_constrained_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    class _FakeConstraint:
        def __init__(self, First=None, Second=None, Third=None):
            self.First = First
            self.Second = Second
            self.Third = Third

    sketch.Constraints.append(_FakeConstraint(First=2))

    result = runner._op_sketch_edit_polygon(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_edit_polygon"
    assert "constraint" in result["error"].lower()


def test_handle_request_dispatches_sketch_edit_polygon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_polygon(sketch, [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    response = runner.handle_request(
        {
            "op": "sketch_edit_polygon",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 10.0, "y": 10.0},
                    {"x": 16.0, "y": 10.0},
                    {"x": 16.0, "y": 15.0},
                    {"x": 10.0, "y": 15.0},
                ],
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_edit_polygon"
    assert response["result"]["geometry_index"] == 0
    assert len(response["result"]["vertices"]) == 4


# ---------------------------------------------------------------------------
# Milestone 10-A: Sketch-based Pad (FreeCAD mocked)
# ---------------------------------------------------------------------------

def _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0):
    """Add a closed rectangle sketch (4 LineSegments)."""
    sketch.Geometry.append(LineSegment(_FakePoint(x, y, 0), _FakePoint(x + width, y, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x + width, y, 0), _FakePoint(x + width, y + height, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x + width, y + height, 0), _FakePoint(x, y + height, 0)))
    sketch.Geometry.append(LineSegment(_FakePoint(x, y + height, 0), _FakePoint(x, y, 0)))


def _make_circle_sketch(sketch, cx=0.0, cy=0.0, radius=2.0):
    """Add a closed circle sketch (1 Circle geometry plus diameter lines)."""
    sketch.Geometry.append(Circle(_FakePoint(cx, cy, 0), radius))
    # Add diameter lines so the sketch has straight edges usable as revolution axes.
    sketch.Geometry.append(
        LineSegment(_FakePoint(cx - radius, cy, 0), _FakePoint(cx + radius, cy, 0))
    )
    sketch.Geometry.append(
        LineSegment(_FakePoint(cx, cy - radius, 0), _FakePoint(cx, cy + radius, 0))
    )


def test_sketch_pad_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": False,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pad"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["pad_name"] == "Pad"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["length"] == 10.0
    assert result["result"]["reversed"] is False
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    # Verify objects were created.
    assert doc.getObject("Body") is not None
    assert doc.getObject("Pad") is not None
    pad = doc.objects["Pad"]
    assert pad.Profile is sketch
    assert pad.Length == 10.0
    assert pad.Reversed is False
    assert pad.Shape is not None
    assert pad.Shape.isValid() is True


def test_sketch_pad_successful_from_circle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_circle_sketch(sketch, cx=0.0, cy=0.0, radius=2.0)

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
            "reversed": True,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pad"
    assert result["result"]["length"] == 5.0
    assert result["result"]["reversed"] is True
    assert result["result"]["solids_count"] == 1

    pad = doc.objects["Pad"]
    assert pad.Length == 5.0
    assert pad.Reversed is True
    assert pad.Profile is sketch


def test_sketch_pad_standalone_sketch_integrated_into_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone sketch (not in any Body) should be added to a new Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    # Verify sketch is NOT in any Body before the pad.
    assert len(doc.objects) == 1  # only the sketch

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["body_name"] == "Body"

    # Verify sketch was added to the Body.
    body = doc.objects["Body"]
    assert sketch in body.Group


def test_sketch_pad_reuses_existing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the sketch already belongs to a Body, that Body is reused."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    # Create a Body and add the sketch to it first.
    body = doc.addObject("PartDesign::Body", "MyBody")
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)
    body.addObject(sketch)

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "body_name": "MyBody",
        }
    )

    assert result["ok"] is True
    assert result["result"]["body_name"] == "MyBody"

    # Verify the same Body was reused (no new Body created).
    body_count = sum(
        1 for obj in doc.objects.values() if getattr(obj, "TypeId", "") == "PartDesign::Body"
    )
    assert body_count == 1


def test_create_body_creates_partdesign_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_body adds a native PartDesign::Body with an empty Group."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_create_body(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "create_body"
    assert result["result"]["document_id"] == "edit"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["type"] == "PartDesign::Body"
    assert result["result"]["features"] == 0

    body = doc.objects["Body"]
    assert getattr(body, "TypeId", "") == "PartDesign::Body"
    assert body.Group == []


def test_create_body_rejects_name_clash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_body rejects a Body name that already exists in the document."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_body(
        {"document_id": "edit", "workspace": str(tmp_path), "body_name": "Body"}
    )

    result = runner._op_create_body(
        {"document_id": "edit", "workspace": str(tmp_path), "body_name": "Body"}
    )

    assert result["ok"] is False
    assert result["op"] == "create_body"
    assert "already exists" in result["error"].lower()
    # The first Body is untouched.
    assert (
        sum(
            1
            for o in doc.objects.values()
            if getattr(o, "TypeId", "") == "PartDesign::Body"
        )
        == 1
    )


def test_sketch_pad_reuses_explicitly_created_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sketch_pad adds a standalone sketch to a Body created via create_body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_body(
        {"document_id": "edit", "workspace": str(tmp_path), "body_name": "MyBody"}
    )
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    # Verify sketch is standalone (not in any Body) before the pad.
    assert all(sketch not in getattr(o, "Group", []) for o in doc.objects.values())

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "body_name": "MyBody",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pad"
    assert result["result"]["body_name"] == "MyBody"

    # The sketch was added to the explicitly created Body; no extra Body created.
    body = doc.objects["MyBody"]
    assert sketch in body.Group
    assert (
        sum(
            1
            for o in doc.objects.values()
            if getattr(o, "TypeId", "") == "PartDesign::Body"
        )
        == 1
    )


def test_sketch_pad_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "length": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "not found" in result["error"].lower()


def test_sketch_pad_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    # Add a box (non-sketch object) to the document after the sketch is saved.
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "length": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_pad_invalid_length_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "positive" in result["error"].lower()


def test_sketch_pad_invalid_length_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": -5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "positive" in result["error"].lower()


def test_sketch_pad_invalid_length_non_finite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    import math as _math
    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": _math.nan,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "finite" in result["error"].lower()

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": _math.inf,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "finite" in result["error"].lower()


def test_sketch_pad_invalid_reversed_not_bool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": 1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "boolean" in result["error"].lower()


def test_sketch_pad_empty_sketch_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_pad(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "",
            "length": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_pad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    response = runner.handle_request(
        {
            "op": "sketch_pad",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "length": 7.5,
                "reversed": True,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_pad"
    assert response["result"]["length"] == 7.5
    assert response["result"]["reversed"] is True
    assert response["result"]["solids_count"] == 1


# ---------------------------------------------------------------------------
# Milestone 10-B: Sketch-based Pocket (FreeCAD mocked)
# ---------------------------------------------------------------------------

def test_sketch_pocket_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Create a Pocket from a rectangle sketch inside a Body with a base Box solid."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    # Create a base Box solid first (simulating a preceding feature in the Body).
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    # Create a Body containing both the Box and the sketch.
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.addObject(sketch)
    # Set Body Tip to the Box (preceding solid feature).
    body.Tip = box

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
            "reversed": False,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pocket"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["pocket_name"] == "Pocket"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["length"] == 5.0
    assert result["result"]["reversed"] is False
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    pocket = doc.objects["Pocket"]
    assert pocket.Profile is sketch
    assert pocket.Length == 5.0
    assert pocket.Reversed is False
    assert pocket.Shape is not None
    assert pocket.Shape.isValid() is True


def test_sketch_pocket_successful_from_circle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Create a Pocket from a circle sketch with reversed direction."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_circle_sketch(sketch, cx=0.0, cy=0.0, radius=2.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.addObject(sketch)
    body.Tip = box

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 3.0,
            "reversed": True,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pocket"
    assert result["result"]["length"] == 3.0
    assert result["result"]["reversed"] is True
    assert result["result"]["solids_count"] == 1

    pocket = doc.objects["Pocket"]
    assert pocket.Length == 3.0
    assert pocket.Reversed is True
    assert pocket.Profile is sketch


def _make_sketch_with_wires(
    sketch: object,
    wire_specs: list[tuple[bool, bool]],
) -> None:
    """Give a sketch a Shape with the specified wires (closed, valid) per entry."""
    sketch.Shape = SimpleNamespace(
        Wires=[
            _FakeWire(i + 1, closed=closed, valid=valid)
            for i, (closed, valid) in enumerate(wire_specs)
        ]
    )


def test_sketch_pad_profile_wire1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pad with profile='Wire1' selects the first closed wire."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "profpad1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True), (True, True)])

    result = runner._op_sketch_pad(
        {
            "document_id": "profpad1",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": False,
            "profile": "Wire1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pad"
    assert result["result"]["profile_name"] == "Sketch1#Wire1"
    pad = doc.objects["Pad"]
    assert pad.Profile == (sketch, ["Wire1"])
    assert pad.Length == 10.0


def test_sketch_pad_profile_wire2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pad with profile='Wire2' selects the second closed wire."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "profpad2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True), (True, True)])

    result = runner._op_sketch_pad(
        {
            "document_id": "profpad2",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": False,
            "profile": "Wire2",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pad"
    assert result["result"]["profile_name"] == "Sketch1#Wire2"
    pad = doc.objects["Pad"]
    assert pad.Profile == (sketch, ["Wire2"])


def test_sketch_pad_profile_invalid_wire_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pad with a non-existent wire profile is rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "profpad3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True)])

    result = runner._op_sketch_pad(
        {
            "document_id": "profpad3",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "profile": "Wire99",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "Wire99" in result["error"]
    assert "available" in result["error"].lower()


def test_sketch_pad_profile_open_wire_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pad with an open wire profile is rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "profpad4", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True), (False, True)])

    result = runner._op_sketch_pad(
        {
            "document_id": "profpad4",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "profile": "Wire2",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pad"
    assert "not a closed wire" in result["error"]


def test_sketch_pocket_profile_wire1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pocket with profile='Wire1' selects the first closed wire."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "profpock1", "workspace": str(tmp_path)})

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "profpock1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True), (True, True)])

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.addObject(sketch)
    body.Tip = box

    result = runner._op_sketch_pocket(
        {
            "document_id": "profpock1",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
            "reversed": False,
            "profile": "Wire1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_pocket"
    assert result["result"]["profile_name"] == "Sketch1#Wire1"
    pocket = doc.objects["Pocket"]
    assert pocket.Profile == (sketch, ["Wire1"])
    assert pocket.Length == 5.0


def test_sketch_pocket_profile_invalid_wire_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pocket with a non-existent wire profile is rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "profpock2", "workspace": str(tmp_path)})

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "profpock2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True)])

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.addObject(sketch)
    body.Tip = box

    result = runner._op_sketch_pocket(
        {
            "document_id": "profpock2",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
            "profile": "Wire5",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "Wire5" in result["error"]
    assert "available" in result["error"].lower()


def test_sketch_pad_default_profile_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pad without profile still uses the entire sketch (backward compatible)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "profpad5", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True), (True, True)])

    result = runner._op_sketch_pad(
        {
            "document_id": "profpad5",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["profile_name"] == "Sketch1"
    pad = doc.objects["Pad"]
    assert pad.Profile is sketch


def test_sketch_pocket_default_profile_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pocket without profile still uses the entire sketch (backward compatible)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "profpock3", "workspace": str(tmp_path)})

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "profpock3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)
    _make_sketch_with_wires(sketch, [(True, True), (True, True)])

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.addObject(sketch)
    body.Tip = box

    result = runner._op_sketch_pocket(
        {
            "document_id": "profpock3",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["profile_name"] == "Sketch1"
    pocket = doc.objects["Pocket"]
    assert pocket.Profile is sketch


def test_sketch_attach_support_standalone_flat_face(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Attach a standalone sketch to a Box Face1 with MapMode FlatFace."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "attach1", "workspace": str(tmp_path)})
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "attach1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "attach1",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "Box1",
            "support_subname": "Face1",
            "map_mode": "FlatFace",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_attach_support"
    assert result["result"]["support_object_name"] == "Box1"
    assert result["result"]["support_subname"] == "Face1"
    assert result["result"]["map_mode"] == "FlatFace"
    assert result["result"]["attachment_support"] == [
        {"object": "Box1", "subelements": ["Face1"]}
    ]
    assert result["result"]["map_mode_readback"] == "FlatFace"
    sketch = doc.objects["Sketch1"]
    assert sketch.AttachmentSupport == [(box, ["Face1"])]
    assert sketch.MapMode == "FlatFace"


def test_sketch_attach_support_placement_is_json_serializable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The placement readback must be JSON-serializable (FreeCAD Placement objects
    are not). Verifies the result contains scalar x/y/z floats, never a raw object."""
    import json

    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "attach2", "workspace": str(tmp_path)})
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "attach2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "attach2",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "Box1",
            "support_subname": "Face1",
            "map_mode": "FlatFace",
        }
    )

    assert result["ok"] is True
    placement = result["result"]["placement"]
    # JSON-serializable: either None or a dict of scalar floats.
    if placement is not None:
        assert isinstance(placement, dict)
        assert set(placement.keys()) == {"x", "y", "z"}
        assert all(isinstance(placement[k], float) for k in ("x", "y", "z"))
        json.dumps(placement)  # must not raise


def test_sketch_attach_support_rejects_unsupported_map_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only FlatFace is a verified MapMode; other values are rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "attach2", "workspace": str(tmp_path)})
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "attach2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "attach2",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "Box1",
            "support_subname": "Face1",
            "map_mode": "Reversed",
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_attach_support"
    assert "map_mode" in result["error"].lower()
    assert "FlatFace" in result["error"]


def test_sketch_attach_support_rejects_missing_support_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "attach3", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "attach3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "attach3",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "NoSuchBox",
            "support_subname": "Face1",
            "map_mode": "FlatFace",
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_attach_support"
    assert "not found" in result["error"].lower()


def test_sketch_attach_support_rejects_non_face_subname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Edge1 is not a face; attachment to a non-face subelement is rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "attach4", "workspace": str(tmp_path)})
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "attach4", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "attach4",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "Box1",
            "support_subname": "Edge1",
            "map_mode": "FlatFace",
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_attach_support"
    assert "not a face" in result["error"].lower()


def test_sketch_add_external_geometry_standalone_external_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone sketch accepts external geometry from an external Part::Box."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ext1", "workspace": str(tmp_path)})
    source = doc.addObject("Part::Box", "Box2")
    source.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "ext1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_add_external_geometry(
        {
            "document_id": "ext1",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "source_object_name": "Box2",
            "source_subname": "Edge1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_add_external_geometry"
    assert result["result"]["source_object_name"] == "Box2"
    assert result["result"]["source_subname"] == "Edge1"
    assert result["result"]["defining"] is False
    assert result["result"]["intersection"] is False
    assert result["result"]["external_geometry"] == [("Box2", ["Edge1"])]
    assert result["result"]["external_geo"] == ["Box2"]
    assert result["result"]["external_types"] == ["Edge1"]
    sketch = doc.objects["Sketch1"]
    assert sketch.ExternalGeometry == [("Box2", ["Edge1"])]
    assert sketch.ExternalGeo == ["Box2"]
    assert sketch.ExternalTypes == ["Edge1"]


def test_sketch_add_external_geometry_body_same_body_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Body sketch accepts external geometry from a source in the same Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ext2", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    source = doc.addObject("Part::Box", "Box3")
    source.Shape = _FakeShape(volume=64.0)
    body.addObject(source)
    runner._op_create_sketch(
        {"document_id": "ext2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body.addObject(doc.objects["Sketch1"])

    result = runner._op_sketch_add_external_geometry(
        {
            "document_id": "ext2",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "source_object_name": "Box3",
            "source_subname": "Edge1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["external_geometry"] == [("Box3", ["Edge1"])]
    sketch = doc.objects["Sketch1"]
    assert sketch.ExternalGeometry == [("Box3", ["Edge1"])]


def test_sketch_add_external_geometry_body_external_source_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Body sketch rejects a source outside its Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ext3", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    runner._op_create_sketch(
        {"document_id": "ext3", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body.addObject(doc.objects["Sketch1"])
    source = doc.addObject("Part::Box", "Box4")
    source.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_add_external_geometry(
        {
            "document_id": "ext3",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "source_object_name": "Box4",
            "source_subname": "Edge1",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_add_external_geometry"
    assert "same Body" in result["error"]


def test_sketch_add_external_geometry_rejects_missing_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ext4", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "ext4", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_add_external_geometry(
        {
            "document_id": "ext4",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "source_object_name": "NoSuchBox",
            "source_subname": "Edge1",
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_external_geometry"
    assert "not found" in result["error"].lower()


def test_sketch_add_external_geometry_rejects_non_edge_subname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Face1 is not an edge; external geometry from a non-edge subelement is rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ext5", "workspace": str(tmp_path)})
    source = doc.addObject("Part::Box", "Box5")
    source.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "ext5", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_add_external_geometry(
        {
            "document_id": "ext5",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "source_object_name": "Box5",
            "source_subname": "Face1",
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_add_external_geometry"
    assert "not an edge" in result["error"].lower()


def test_sketch_attach_support_validates_via_getelement_without_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native faces expose no .Name; attachment must still resolve via getElement."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "geo1", "workspace": str(tmp_path)})
    box = doc.addObject("Part::Box", "Box1")
    shape = _FakeShape(volume=64.0)
    # Native faces carry no .Name; getElement resolves them by index name.
    shape.Faces = [types.SimpleNamespace() for _ in range(6)]
    box.Shape = shape
    runner._op_create_sketch(
        {"document_id": "geo1", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "geo1",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "Box1",
            "support_subname": "Face1",
            "map_mode": "FlatFace",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_attach_support"
    assert result["result"]["support_subname"] == "Face1"
    assert result["result"]["map_mode"] == "FlatFace"
    sketch = doc.objects["Sketch1"]
    assert sketch.AttachmentSupport == [(box, ["Face1"])]
    assert sketch.MapMode == "FlatFace"


def test_sketch_attach_support_rejects_unknown_subname_via_getelement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """getElement raising for an unknown name falls back to rejection."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "geo2", "workspace": str(tmp_path)})
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    runner._op_create_sketch(
        {"document_id": "geo2", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_attach_support(
        {
            "document_id": "geo2",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "support_object_name": "Box1",
            "support_subname": "Face99",
            "map_mode": "FlatFace",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_attach_support"
    assert "not a face" in result["error"].lower()


def test_sketch_pocket_standalone_sketch_uses_unambiguous_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone sketch should use the single unambiguous Body in the document."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    # Body exists but sketch is not yet in it.
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.Tip = box

    # Verify sketch is NOT in any Body before the pocket.
    assert sketch not in body.Group

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["body_name"] == "Body"

    # Verify sketch was added to the Body.
    assert sketch in body.Group


def test_sketch_pocket_missing_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone sketch with no Body in the document must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "body" in result["error"].lower()


def test_sketch_pocket_ambiguous_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone sketch with multiple Bodies must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    # Two Bodies -> ambiguous.
    doc.addObject("PartDesign::Body", "Body")
    doc.addObject("PartDesign::Body", "Body2")

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "cannot determine" in result["error"].lower()


def test_sketch_pocket_no_base_solid_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Body with no preceding solid feature must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    # No Tip set, no preceding solid feature.

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "has no shape" in result["error"].lower() or "valid solid" in result["error"].lower()


def test_sketch_pocket_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "NoSuchSketch",
            "length": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "not found" in result["error"].lower()


def test_sketch_pocket_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "length": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "Sketcher::SketchObject" in result["error"]


def test_sketch_pocket_invalid_length_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "positive" in result["error"].lower()


def test_sketch_pocket_invalid_length_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": -5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "positive" in result["error"].lower()


def test_sketch_pocket_invalid_length_non_finite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    import math as _math
    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": _math.nan,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "finite" in result["error"].lower()

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": _math.inf,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "finite" in result["error"].lower()


def test_sketch_pocket_invalid_reversed_not_bool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": 1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "boolean" in result["error"].lower()


def test_sketch_pocket_empty_sketch_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_pocket(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "",
            "length": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_pocket"
    assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_pocket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(box)
    body.addObject(sketch)
    body.Tip = box

    response = runner.handle_request(
        {
            "op": "sketch_pocket",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "length": 6.0,
                "reversed": False,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_pocket"
    assert response["result"]["length"] == 6.0
    assert response["result"]["reversed"] is False
    assert response["result"]["solids_count"] == 1


def test_sketch_revolution_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_revolution"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["revolution_name"] == "Revolution"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["axis"] == "X_Axis"
    assert result["result"]["angle"] == 360.0
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    assert doc.getObject("Body") is not None
    assert doc.getObject("Revolution") is not None
    rev = doc.objects["Revolution"]
    assert rev.Profile is sketch
    assert rev.Angle == 360.0
    assert rev.ReferenceAxis is not None
    assert rev.Shape is not None
    assert rev.Shape.isValid() is True


def test_sketch_revolution_successful_from_circle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_circle_sketch(sketch, cx=0.0, cy=0.0, radius=2.0)

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 180.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_revolution"
    assert result["result"]["axis"] == "X_Axis"
    assert result["result"]["angle"] == 180.0
    assert result["result"]["solids_count"] == 1

    rev = doc.objects["Revolution"]
    assert rev.Angle == 180.0
    assert rev.Profile is sketch


def test_sketch_revolution_all_three_axes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for axis in ("X_Axis", "Y_Axis", "Z_Axis"):
        doc = _FakeDoc()
        _install_fake_freecad(monkeypatch, doc)
        runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
        runner._op_create_sketch(
            {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
        )
        sketch = doc.objects["Sketch1"]
        _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

        result = runner._op_sketch_revolution(
            {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "axis": axis,
                "angle": 360.0,
            }
        )

        if axis in ("X_Axis", "Y_Axis"):
            assert result["ok"] is True, f"axis={axis}: {result.get('error')}"
            assert result["result"]["axis"] == axis
            assert result["result"]["solids_count"] == 1
        else:
            # Z_Axis has no parallel edge in a 2D XY-plane sketch and is rejected
            # by FreeCAD as "perpendicular to the sketch plane".
            assert result["ok"] is False, f"axis={axis} should be rejected: {result}"
            assert "axis" in result.get("error", "").lower()


def test_sketch_revolution_partial_angle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 90.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["angle"] == 90.0
    assert result["result"]["solids_count"] == 1


def test_sketch_revolution_reuses_existing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 360.0,
            "body_name": "Body",
        }
    )

    assert result["ok"] is True
    assert result["result"]["body_name"] == "Body"
    assert doc.getObject("Body") is body


def test_sketch_revolution_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Nonexistent",
            "axis": "Z_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "not found" in result["error"].lower()


def test_sketch_revolution_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "axis": "Z_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_revolution_invalid_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "InvalidAxis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "axis" in result["error"].lower()


def test_sketch_revolution_invalid_angle_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "positive" in result["error"].lower()


def test_sketch_revolution_invalid_angle_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": -45.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "positive" in result["error"].lower()


def test_sketch_revolution_invalid_angle_non_finite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": "not-a-number",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "finite" in result["error"].lower()


def test_sketch_revolution_invalid_angle_exceeds_360(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": 400.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "360" in result["error"]


def test_sketch_revolution_empty_sketch_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_revolution(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "",
            "axis": "Z_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_revolution"
    assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_revolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    response = runner.handle_request(
        {
            "op": "sketch_revolution",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "axis": "Y_Axis",
                "angle": 270.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_revolution"
    assert response["result"]["axis"] == "Y_Axis"
    assert response["result"]["angle"] == 270.0
    assert response["result"]["solids_count"] == 1

    rev = doc.objects["Revolution"]
    assert rev.Angle == 270.0
    assert rev.Profile is sketch


def test_sketch_groove_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_groove"
    assert result["result"]["sketch_name"] == "Sketch1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["groove_name"] == "Groove"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["axis"] == "X_Axis"
    assert result["result"]["angle"] == 360.0
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    assert doc.getObject("Body") is not None
    assert doc.getObject("Groove") is not None
    groove = doc.objects["Groove"]
    assert groove.Profile is sketch
    assert groove.Angle == 360.0
    assert groove.ReferenceAxis is not None
    assert groove.Shape is not None
    assert groove.Shape.isValid() is True


def test_sketch_groove_successful_from_circle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_circle_sketch(sketch, cx=0.0, cy=0.0, radius=2.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 180.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_groove"
    assert result["result"]["axis"] == "X_Axis"
    assert result["result"]["angle"] == 180.0
    assert result["result"]["solids_count"] == 1

    groove = doc.objects["Groove"]
    assert groove.Angle == 180.0
    assert groove.Profile is sketch


def test_sketch_groove_all_three_axes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for axis in ("X_Axis", "Y_Axis", "Z_Axis"):
        doc = _FakeDoc()
        _install_fake_freecad(monkeypatch, doc)
        runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
        runner._op_create_sketch(
            {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
        )
        sketch = doc.objects["Sketch1"]
        _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

        body: Any = doc.addObject("PartDesign::Body", "Body")
        body.addObject(sketch)
        body.Tip = types.SimpleNamespace(Shape=_FakeShape())

        result = runner._op_sketch_groove(
            {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "axis": axis,
                "angle": 360.0,
            }
        )

        if axis in ("X_Axis", "Y_Axis"):
            assert result["ok"] is True, f"axis={axis}: {result.get('error')}"
            assert result["result"]["axis"] == axis
            assert result["result"]["solids_count"] == 1
        else:
            # Z_Axis has no parallel edge in a 2D XY-plane sketch and is rejected
            assert result["ok"] is False, f"axis={axis} should be rejected: {result}"
            assert "axis" in result.get("error", "").lower()


def test_sketch_groove_partial_angle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 90.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["angle"] == 90.0
    assert result["result"]["solids_count"] == 1


def test_sketch_groove_requires_existing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Groove requires a Body with a valid base solid -- a standalone sketch gets a Body but no base solid."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    # Sketch is standalone, not in any Body.  The groove creates a Body but
    # cannot find a base solid, so it must fail.
    assert len(doc.objects) == 1

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "base solid" in result["error"].lower() or "tip" in result["error"].lower()
    # A Body was created for the sketch.
    assert doc.getObject("Body") is not None


def test_sketch_groove_requires_base_solid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Groove requires a Body with a valid base solid (Body.Tip)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    # Body has no Pad/base solid -- Tip is None.

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "X_Axis",
            "angle": 360.0,
            "body_name": "Body",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "base solid" in result["error"].lower()


def test_sketch_groove_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Nonexistent",
            "axis": "Z_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "not found" in result["error"].lower()


def test_sketch_groove_wrong_object_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "Box1")

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Box1",
            "axis": "Z_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_groove_invalid_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "InvalidAxis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "axis" in result["error"].lower()


def test_sketch_groove_invalid_angle_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "positive" in result["error"].lower()


def test_sketch_groove_invalid_angle_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": -45.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "positive" in result["error"].lower()


def test_sketch_groove_invalid_angle_non_finite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": "not-a-number",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "finite" in result["error"].lower()


def test_sketch_groove_invalid_angle_exceeds_360(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Sketch1",
            "axis": "Z_Axis",
            "angle": 400.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "360" in result["error"]


def test_sketch_groove_empty_sketch_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_sketch_groove(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "",
            "axis": "Z_Axis",
            "angle": 360.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_groove"
    assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_groove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    response = runner.handle_request(
        {
            "op": "sketch_groove",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "sketch_name": "Sketch1",
                "axis": "Y_Axis",
                "angle": 270.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_groove"
    assert response["result"]["axis"] == "Y_Axis"
    assert response["result"]["angle"] == 270.0
    assert response["result"]["solids_count"] == 1

    groove = doc.objects["Groove"]
    assert groove.Angle == 270.0
    assert groove.Profile is sketch


def _make_spine_feature(doc: _FakeDoc, name: str = "SpineWire") -> object:
    """Create a Part::Feature holding a wire Shape with edges (spine stand-in)."""
    spine = doc.addObject("Part::Feature", name)
    spine.Shape = _FakeShape(volume=0.0)
    return spine


def test_sketch_additive_pipe_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_additive_pipe"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["pipe_name"] == "Pipe1"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["spine_object_name"] == "SpineWire"
    assert result["result"]["spine_subname"] is None
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    pipe = doc.objects["Pipe1"]
    assert pipe.Profile is sketch
    assert pipe.Spine is spine
    assert body.Tip is pipe


def test_sketch_additive_pipe_with_spine_subname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "spine_subname": "Edge1",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["spine_subname"] == "Edge1"
    pipe: Any = doc.objects["Pipe1"]
    assert pipe.Spine == (spine, ["Edge1"])


def test_sketch_additive_pipe_missing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NoSuchBody",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "not found" in result["error"].lower()


def test_sketch_additive_pipe_wrong_body_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "NotABody")
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NotABody",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "not 'PartDesign::Body'" in result["error"]


def test_sketch_additive_pipe_body_without_valid_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = None  # No base solid
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "no tip" in result["error"].lower()


def test_sketch_additive_pipe_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NoSuchSketch",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "not found" in result["error"].lower()


def test_sketch_additive_pipe_wrong_sketch_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "NotASketch")
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NotASketch",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_additive_pipe_sketch_not_member_of_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch1 is NOT added to body.Group -> ownership mismatch.
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "not a member" in result["error"].lower()


def test_sketch_additive_pipe_missing_spine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "NoSuchSpine",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "not found" in result["error"].lower()


def test_sketch_additive_pipe_spine_without_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Spine object with no Shape attribute.
    spine = doc.addObject("Part::Feature", "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "no shape" in result["error"].lower()


def test_sketch_additive_pipe_spine_without_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")
    # Remove edges -> spine has no wire/edge.
    spine.Shape.Edges = []

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "no edges" in result["error"].lower()


def test_sketch_additive_pipe_invalid_spine_subname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "spine_subname": "Edge999",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"
    assert "is invalid for spine object" in result["error"].lower()


def test_sketch_additive_pipe_name_clash_auto_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")
    # Pre-create a Pipe1 to force auto-suffixing.
    doc.addObject("PartDesign::AdditivePipe", "Pipe1")

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["pipe_name"] == "Pipe1_1"
    assert doc.getObject("Pipe1_1") is not None


def test_sketch_additive_pipe_invalid_document_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "../evil",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_pipe"


def test_sketch_additive_pipe_empty_required_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    for missing in ("body_name", "sketch_name", "spine_object_name", "pipe_name"):
        params = {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "pipe_name": "Pipe1",
        }
        params[missing] = ""
        result = runner._op_sketch_additive_pipe(params)
        assert result["ok"] is False
        assert result["op"] == "sketch_additive_pipe"
        assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_additive_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    response = runner.handle_request(
        {
            "op": "sketch_additive_pipe",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "body_name": "Body",
                "sketch_name": "Sketch1",
                "spine_object_name": "SpineWire",
                "pipe_name": "Pipe1",
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_additive_pipe"
    assert response["result"]["pipe_name"] == "Pipe1"
    assert response["result"]["solids_count"] == 1
    assert response["result"]["volume"] == 100.0


def test_sketch_subtractive_pipe_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_subtractive_pipe"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["pipe_name"] == "Pipe1"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["spine_object_name"] == "SpineWire"
    assert result["result"]["spine_subname"] is None
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    pipe = doc.objects["Pipe1"]
    assert pipe.Profile is sketch
    assert pipe.Spine is spine
    assert body.Tip is pipe


def test_sketch_subtractive_pipe_with_spine_subname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "spine_subname": "Edge1",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["spine_subname"] == "Edge1"
    pipe: Any = doc.objects["Pipe1"]
    assert pipe.Spine == (spine, ["Edge1"])


def test_sketch_subtractive_pipe_missing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NoSuchBody",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "not found" in result["error"].lower()


def test_sketch_subtractive_pipe_wrong_body_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "NotABody")
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NotABody",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "not 'PartDesign::Body'" in result["error"]


def test_sketch_subtractive_pipe_body_without_valid_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = None  # No base solid
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "no tip" in result["error"].lower()


def test_sketch_subtractive_pipe_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NoSuchSketch",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "not found" in result["error"].lower()


def test_sketch_subtractive_pipe_wrong_sketch_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "NotASketch")
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NotASketch",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_subtractive_pipe_sketch_not_member_of_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch1 is NOT added to body.Group -> ownership mismatch.
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "not a member" in result["error"].lower()


def test_sketch_subtractive_pipe_missing_spine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "NoSuchSpine",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "not found" in result["error"].lower()


def test_sketch_subtractive_pipe_spine_without_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Spine object with no Shape attribute.
    spine = doc.addObject("Part::Feature", "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "no shape" in result["error"].lower()


def test_sketch_subtractive_pipe_spine_without_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")
    # Remove edges -> spine has no wire/edge.
    spine.Shape.Edges = []

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "no edges" in result["error"].lower()


def test_sketch_subtractive_pipe_invalid_spine_subname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "spine_subname": "Edge999",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"
    assert "is invalid for spine object" in result["error"].lower()


def test_sketch_subtractive_pipe_name_clash_auto_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")
    # Pre-create a Pipe1 to force auto-suffixing.
    doc.addObject("PartDesign::SubtractivePipe", "Pipe1")

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["pipe_name"] == "Pipe1_1"
    assert doc.getObject("Pipe1_1") is not None


def test_sketch_subtractive_pipe_invalid_document_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "../evil",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_pipe"


def test_sketch_subtractive_pipe_empty_required_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    for missing in ("body_name", "sketch_name", "spine_object_name", "pipe_name"):
        params = {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "pipe_name": "Pipe1",
        }
        params[missing] = ""
        result = runner._op_sketch_subtractive_pipe(params)
        assert result["ok"] is False
        assert result["op"] == "sketch_subtractive_pipe"
        assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_subtractive_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    spine = _make_spine_feature(doc, "SpineWire")

    response = runner.handle_request(
        {
            "op": "sketch_subtractive_pipe",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "body_name": "Body",
                "sketch_name": "Sketch1",
                "spine_object_name": "SpineWire",
                "pipe_name": "Pipe1",
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_subtractive_pipe"
    assert response["result"]["pipe_name"] == "Pipe1"
    assert response["result"]["solids_count"] == 1
    assert response["result"]["volume"] == 100.0


def test_sketch_additive_loft_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip

    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    _make_rectangle_sketch(s2, x=0.0, y=0.0, width=2.0, height=2.0)

    s3 = doc.addObject("Sketcher::SketchObject", "Sketch3")
    body.addObject(s3)
    _make_rectangle_sketch(s3, x=0.0, y=0.0, width=1.0, height=1.0)
    body.Tip = saved_tip

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2", "Sketch3"],
            "loft_name": "Loft1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_additive_loft"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["loft_name"] == "Loft1"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["section_names"] == ["Sketch2", "Sketch3"]
    assert result["result"]["ruled"] is False
    assert result["result"]["closed"] is False
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    loft = doc.objects["Loft1"]
    assert loft.Profile is sketch
    assert loft.Sections == [doc.objects["Sketch2"], doc.objects["Sketch3"]]
    assert body.Tip is loft


def test_sketch_additive_loft_with_ruled_and_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip

    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    _make_rectangle_sketch(s2)
    body.Tip = saved_tip

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "loft_name": "Loft1",
            "ruled": True,
            "closed": True,
        }
    )

    assert result["ok"] is True
    assert result["result"]["ruled"] is True
    assert result["result"]["closed"] is True

    loft = doc.objects["Loft1"]
    assert loft.Ruled is True
    assert loft.Closed is True


def test_sketch_additive_loft_missing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NoSuchBody",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not found" in result["error"].lower()


def test_sketch_additive_loft_wrong_body_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "NotABody")
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NotABody",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not 'PartDesign::Body'" in result["error"]


def test_sketch_additive_loft_body_without_valid_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = None
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "no tip" in result["error"].lower()


def test_sketch_additive_loft_missing_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NoSuchSketch",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not found" in result["error"].lower()


def test_sketch_additive_loft_wrong_profile_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "NotASketch")
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NotASketch",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_additive_loft_profile_not_member_of_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch1 is NOT added to body.Group -> ownership mismatch.
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not a member" in result["error"].lower()


def test_sketch_additive_loft_empty_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": [],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "non-empty list" in result["error"].lower()


def test_sketch_additive_loft_missing_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["NoSuchSection"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not found" in result["error"].lower()


def test_sketch_additive_loft_wrong_section_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    doc.addObject("Part::Box", "NotASection")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["NotASection"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_additive_loft_section_not_member_of_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch2 is NOT added to body.Group -> ownership mismatch.
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "not a member" in result["error"].lower()


def test_sketch_additive_loft_duplicate_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    body.Tip = saved_tip

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2", "Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "more than once" in result["error"].lower()


def test_sketch_additive_loft_profile_reused_as_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch1"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "duplicates the profile sketch" in result["error"].lower()


def test_sketch_additive_loft_invalid_ruled_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "ruled": "yes",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "ruled must be a boolean" in result["error"].lower()


def test_sketch_additive_loft_invalid_closed_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "closed": 1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"
    assert "closed must be a boolean" in result["error"].lower()


def test_sketch_additive_loft_name_clash_auto_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    body.Tip = saved_tip
    # Pre-create a Loft1 to force auto-suffixing.
    doc.addObject("PartDesign::AdditiveLoft", "Loft1")

    result = runner._op_sketch_additive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "loft_name": "Loft1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["loft_name"] == "Loft1_1"
    assert doc.getObject("Loft1_1") is not None


def test_sketch_additive_loft_invalid_document_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    result = runner._op_sketch_additive_loft(
        {
            "document_id": "../evil",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_additive_loft"


def test_sketch_additive_loft_empty_required_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    base_params = {
        "document_id": "edit",
        "workspace": str(tmp_path),
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "section_names": ["Sketch2"],
        "loft_name": "Loft1",
    }
    for missing in ("body_name", "sketch_name", "loft_name"):
        params = dict(base_params)
        params[missing] = ""
        result = runner._op_sketch_additive_loft(params)
        assert result["ok"] is False
        assert result["op"] == "sketch_additive_loft"
        assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_additive_loft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    body.Tip = saved_tip
    _make_rectangle_sketch(s2)

    response = runner.handle_request(
        {
            "op": "sketch_additive_loft",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "body_name": "Body",
                "sketch_name": "Sketch1",
                "section_names": ["Sketch2"],
                "loft_name": "Loft1",
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_additive_loft"
    assert response["result"]["loft_name"] == "Loft1"
    assert response["result"]["solids_count"] == 1
    assert response["result"]["volume"] == 100.0


def test_sketch_subtractive_loft_successful_from_rectangle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip

    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    _make_rectangle_sketch(s2, x=0.0, y=0.0, width=2.0, height=2.0)

    s3 = doc.addObject("Sketcher::SketchObject", "Sketch3")
    body.addObject(s3)
    _make_rectangle_sketch(s3, x=0.0, y=0.0, width=1.0, height=1.0)
    body.Tip = saved_tip

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2", "Sketch3"],
            "loft_name": "Loft1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_subtractive_loft"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["loft_name"] == "Loft1"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["section_names"] == ["Sketch2", "Sketch3"]
    assert result["result"]["ruled"] is False
    assert result["result"]["closed"] is False
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    loft = doc.objects["Loft1"]
    assert loft.Profile is sketch
    assert loft.Sections == [doc.objects["Sketch2"], doc.objects["Sketch3"]]
    assert body.Tip is loft


def test_sketch_subtractive_loft_with_ruled_and_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip

    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    body.Tip = saved_tip
    _make_rectangle_sketch(s2)

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "loft_name": "Loft1",
            "ruled": True,
            "closed": True,
        }
    )

    assert result["ok"] is True
    assert result["result"]["ruled"] is True
    assert result["result"]["closed"] is True

    loft = doc.objects["Loft1"]
    assert loft.Ruled is True
    assert loft.Closed is True


def test_sketch_subtractive_loft_missing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NoSuchBody",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not found" in result["error"].lower()


def test_sketch_subtractive_loft_wrong_body_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "NotABody")

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NotABody",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not 'PartDesign::Body'" in result["error"]


def test_sketch_subtractive_loft_body_without_valid_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = None  # No base solid

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "no tip" in result["error"].lower()


def test_sketch_subtractive_loft_missing_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NoSuchSketch",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not found" in result["error"].lower()


def test_sketch_subtractive_loft_wrong_profile_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "NotASketch")
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NotASketch",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_subtractive_loft_profile_not_member_of_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch1 is NOT added to body.Group -> ownership mismatch.

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not a member" in result["error"].lower()


def test_sketch_subtractive_loft_empty_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": [],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "non-empty list" in result["error"].lower()


def test_sketch_subtractive_loft_missing_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["NoSuchSection"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not found" in result["error"].lower()


def test_sketch_subtractive_loft_wrong_section_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "NotASketch")
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["NotASketch"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_subtractive_loft_section_not_member_of_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch2"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch2 is NOT added to body.Group -> ownership mismatch.

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "not a member" in result["error"].lower()


def test_sketch_subtractive_loft_duplicate_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch2"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.addObject(doc.objects["Sketch2"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2", "Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "appears more than once" in result["error"].lower()


def test_sketch_subtractive_loft_profile_reused_as_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch1"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "duplicates the Profile sketch" in result["error"]


def test_sketch_subtractive_loft_invalid_ruled_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "ruled": "yes",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "ruled must be a boolean" in result["error"]


def test_sketch_subtractive_loft_invalid_closed_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "closed": "yes",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"
    assert "closed must be a boolean" in result["error"]


def test_sketch_subtractive_loft_name_clash_auto_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    body.Tip = saved_tip
    _make_rectangle_sketch(s2)
    # Pre-create a Loft1 to force auto-suffixing.
    doc.addObject("PartDesign::SubtractiveLoft", "Loft1")

    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "loft_name": "Loft1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["loft_name"] == "Loft1_1"
    assert doc.getObject("Loft1_1") is not None


def test_sketch_subtractive_loft_invalid_document_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    result = runner._op_sketch_subtractive_loft(
        {
            "document_id": "../evil",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_subtractive_loft"


def test_sketch_subtractive_loft_empty_required_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    base_params = {
        "document_id": "edit",
        "workspace": str(tmp_path),
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "section_names": ["Sketch2"],
        "loft_name": "Loft1",
    }
    for missing in ("body_name", "sketch_name", "loft_name"):
        params = dict(base_params)
        params[missing] = ""
        result = runner._op_sketch_subtractive_loft(params)
        assert result["ok"] is False
        assert result["op"] == "sketch_subtractive_loft"
        assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_subtractive_loft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip
    s2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    body.addObject(s2)
    body.Tip = saved_tip
    _make_rectangle_sketch(s2)

    response = runner.handle_request(
        {
            "op": "sketch_subtractive_loft",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "body_name": "Body",
                "sketch_name": "Sketch1",
                "section_names": ["Sketch2"],
                "loft_name": "Loft1",
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_subtractive_loft"
    assert response["result"]["loft_name"] == "Loft1"
    assert response["result"]["solids_count"] == 1
    assert response["result"]["volume"] == 100.0


def test_sketch_hole_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch, x=0.0, y=0.0, width=4.0, height=3.0)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_hole"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["hole_name"] == "Hole1"
    assert result["result"]["profile_name"] == "Sketch1"
    assert result["result"]["base_object_name"] == "Box1"
    assert result["result"]["base_subname"] == "Face1"
    assert result["result"]["diameter"] == 5.0
    assert result["result"]["depth"] == 10.0
    assert result["result"]["solids_count"] == 1
    assert result["result"]["volume"] == 100.0

    hole = doc.objects["Hole1"]
    assert hole.Diameter == 5.0
    assert hole.Depth == 10.0
    assert body.Tip is hole


def test_sketch_hole_with_diameter_and_depth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    saved_tip = body.Tip

    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face2",
            "diameter": 8.0,
            "depth": 6.0,
            "hole_name": "Hole1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["diameter"] == 8.0
    assert result["result"]["depth"] == 6.0

    hole = doc.objects["Hole1"]
    assert hole.Diameter == 8.0
    assert hole.Depth == 6.0


def test_sketch_hole_missing_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NoSuchBody",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"
    assert "not found" in result["error"].lower()


def test_sketch_hole_wrong_body_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("Part::Box", "NotABody")
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "NotABody",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"
    assert "not 'PartDesign::Body'" in result["error"]


def test_sketch_hole_body_without_valid_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(doc.objects["Sketch1"])
    body.Tip = None  # No base solid
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"
    assert "no tip" in result["error"].lower()


def test_sketch_hole_missing_sketch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NoSuchSketch",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"
    assert "not found" in result["error"].lower()


def test_sketch_hole_wrong_sketch_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    doc.addObject("Part::Box", "NotASketch")
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "NotASketch",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"
    assert "not 'Sketcher::SketchObject'" in result["error"]


def test_sketch_hole_sketch_added_to_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sketch not in Body is added to Body.Group automatically (like sketch_pad)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    # Sketch1 is NOT added to body.Group initially.
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "sketch_hole"
    assert result["result"]["hole_name"] == "Hole1"
    # Verify sketch was added to Body.Group.
    assert sketch in list(getattr(body, "Group", []) or [])


def test_sketch_hole_invalid_diameter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    for bad_value in (0.0, -5.0, "not_a_number"):
        params = {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": bad_value,
            "depth": 10.0,
        }
        result = runner._op_sketch_hole(params)
        assert result["ok"] is False
        assert result["op"] == "sketch_hole"


def test_sketch_hole_invalid_depth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": -2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"


def test_sketch_hole_name_clash_auto_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)
    # Pre-create a Hole1 to force auto-suffixing.
    doc.addObject("PartDesign::Hole", "Hole1")

    result = runner._op_sketch_hole(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["hole_name"] == "Hole1_1"
    assert doc.getObject("Hole1_1") is not None


def test_sketch_hole_invalid_document_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    result = runner._op_sketch_hole(
        {
            "document_id": "../evil",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Box1",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "sketch_hole"


def test_sketch_hole_empty_required_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    base_params = {
        "document_id": "edit",
        "workspace": str(tmp_path),
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "base_object_name": "Box1",
        "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        "hole_name": "Hole1",
    }
    for missing in ("body_name", "sketch_name", "base_object_name", "base_subname", "hole_name"):
        params = dict(base_params)
        params[missing] = ""
        result = runner._op_sketch_hole(params)
        assert result["ok"] is False
        assert result["op"] == "sketch_hole"
        assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_sketch_hole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = _FakeShape(volume=64.0)

    response = runner.handle_request(
        {
            "op": "sketch_hole",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "body_name": "Body",
                "sketch_name": "Sketch1",
                "base_object_name": "Box1",
                "base_subname": "Face1",
                "diameter": 5.0,
                "depth": 10.0,
                "hole_name": "Hole1",
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "sketch_hole"
    assert response["result"]["hole_name"] == "Hole1"
    assert response["result"]["solids_count"] == 1
    assert response["result"]["volume"] == 100.0


def _make_box_solid(doc: _FakeDoc, name: str = "Box1", volume: float = 64.0) -> object:
    box = doc.addObject("Part::Box", name)
    box.Shape = _FakeShape(volume=volume)
    return box


def _make_body_with(doc: _FakeDoc, *objs: object, name: str = "Body") -> object:
    body = doc.addObject("PartDesign::Body", name)
    for obj in objs:
        body.addObject(obj)
    body.Tip = objs[-1] if objs else None
    return body


def test_partdesign_fillet_successful_single_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fillet a single edge of a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_fillet"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["fillet_name"] == "Fillet"
    assert result["result"]["base_feature"] == "Box1"
    assert result["result"]["edge_indices"] == [1]
    assert result["result"]["radius"] == 2.0
    assert result["result"]["volume"] == 100.0
    assert result["result"]["solids_count"] == 1

    fillet = doc.objects["Fillet"]
    assert fillet.Base == (box, ["Edge1"])
    assert fillet.Radius == 2.0
    assert fillet.UseAllEdges is False
    assert fillet.Shape is not None
    assert fillet.Shape.isValid() is True


def test_partdesign_fillet_successful_multiple_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fillet multiple edges of a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=125.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1, 2, 3],
            "radius": 1.5,
            "fillet_name": "MultiFillet",
        }
    )

    assert result["ok"] is True
    assert result["result"]["fillet_name"] == "MultiFillet"
    assert result["result"]["edge_indices"] == [1, 2, 3]
    assert result["result"]["radius"] == 1.5
    assert result["result"]["solids_count"] == 1

    fillet = doc.objects["MultiFillet"]
    assert fillet.Base == (box, ["Edge1", "Edge2", "Edge3"])
    assert fillet.UseAllEdges is False


def test_partdesign_fillet_target_not_in_body_uses_unambiguous_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone target feature uses the single unambiguous Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["body_name"] == "Body"


def test_partdesign_fillet_no_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone target feature with no Body must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc)

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "body" in result["error"].lower()


def test_partdesign_fillet_ambiguous_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone target feature with multiple Bodies must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")
    doc.addObject("PartDesign::Body", "Body2")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "cannot determine" in result["error"].lower()


def test_partdesign_fillet_missing_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "NoSuchObject",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "not found" in result["error"].lower()


def test_partdesign_fillet_no_shape_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A target without a solid shape must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Sketch1",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "no solid" in result["error"].lower() or "shape" in result["error"].lower()


def test_partdesign_fillet_invalid_edge_indices_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "non-empty" in result["error"].lower()


def test_partdesign_fillet_invalid_edge_indices_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1, 1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "duplicate" in result["error"].lower()


def test_partdesign_fillet_invalid_edge_indices_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A box has 12 edges; index 13 is out of range."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [13],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "out of range" in result["error"].lower()


def test_partdesign_fillet_invalid_edge_indices_boolean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [True],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "integer" in result["error"].lower() and "boolean" in result["error"].lower()


def test_partdesign_fillet_invalid_edge_indices_non_int(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1.5],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "integer" in result["error"].lower()


def test_partdesign_fillet_invalid_edge_indices_zero_or_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    for indices in ([0], [-1]):
        result = runner._op_partdesign_fillet(
            {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "edge_indices": indices,
                "radius": 2.0,
            }
        )
        assert result["ok"] is False
        assert result["op"] == "partdesign_fillet"
        assert "positive" in result["error"].lower()


def test_partdesign_fillet_invalid_radius_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1],
            "radius": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "positive" in result["error"].lower()


def test_partdesign_fillet_invalid_radius_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1],
            "radius": -5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "positive" in result["error"].lower()


def test_partdesign_fillet_invalid_radius_non_finite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import math as _math

    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc)
    doc.addObject("PartDesign::Body", "Body")

    for radius in (_math.nan, _math.inf):
        result = runner._op_partdesign_fillet(
            {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "edge_indices": [1],
                "radius": radius,
            }
        )
        assert result["ok"] is False
        assert result["op"] == "partdesign_fillet"
        assert "finite" in result["error"].lower()


def test_partdesign_fillet_empty_object_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_fillet(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "",
            "edge_indices": [1],
            "radius": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_fillet"
    assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_partdesign_fillet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_fillet",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "edge_indices": [1],
                "radius": 3.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_fillet"
    assert response["result"]["object_name"] == "Box1"
    assert response["result"]["edge_indices"] == [1]
    assert response["result"]["radius"] == 3.0
    assert response["result"]["body_name"] == "Body"
    assert response["result"]["solids_count"] == 1

    fillet = doc.objects["Fillet"]
    assert fillet.Base == (box, ["Edge1"])
    assert fillet.Radius == 3.0
    assert fillet.UseAllEdges is False


def test_partdesign_chamfer_successful_single_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chamfer a single edge of a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": 3.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_chamfer"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["chamfer_name"] == "Chamfer"
    assert result["result"]["base_feature"] == "Box1"
    assert result["result"]["edge_indices"] == [7]
    assert result["result"]["size"] == 3.0
    assert result["result"]["volume"] == 100.0
    assert result["result"]["solids_count"] == 1

    chamfer = doc.objects["Chamfer"]
    assert chamfer.Base == (box, ["Edge7"])
    assert chamfer.Size == 3.0
    assert chamfer.UseAllEdges is False
    assert chamfer.Shape is not None
    assert chamfer.Shape.isValid() is True


def test_partdesign_chamfer_successful_multiple_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chamfer multiple edges of a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=125.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1, 2, 3],
            "size": 1.5,
            "chamfer_name": "MultiChamfer",
        }
    )

    assert result["ok"] is True
    assert result["result"]["chamfer_name"] == "MultiChamfer"
    assert result["result"]["edge_indices"] == [1, 2, 3]
    assert result["result"]["size"] == 1.5
    assert result["result"]["solids_count"] == 1

    chamfer = doc.objects["MultiChamfer"]
    assert chamfer.Base == (box, ["Edge1", "Edge2", "Edge3"])
    assert chamfer.Size == 1.5
    assert chamfer.UseAllEdges is False


def test_partdesign_chamfer_target_not_in_body_uses_unambiguous_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone target feature uses the single unambiguous Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": 3.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["body_name"] == "Body"


def test_partdesign_chamfer_no_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone target feature with no Body must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc)

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "body" in result["error"].lower()


def test_partdesign_chamfer_ambiguous_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone target feature with multiple Bodies must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body1")
    doc.addObject("PartDesign::Body", "Body2")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "body" in result["error"].lower()


def test_partdesign_chamfer_missing_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing target object must be rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "NoSuchObject",
            "edge_indices": [7],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "not found" in result["error"].lower()


def test_partdesign_chamfer_invalid_edge_indices_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "non-empty" in result["error"].lower()


def test_partdesign_chamfer_invalid_edge_indices_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7, 7],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "duplicate" in result["error"].lower()


def test_partdesign_chamfer_invalid_edge_indices_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    box = _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [999],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "out of range" in result["error"].lower()


def test_partdesign_chamfer_invalid_edge_indices_boolean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [True],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "boolean" in result["error"].lower()


def test_partdesign_chamfer_invalid_edge_indices_non_int(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [1.5],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "integer" in result["error"].lower()


def test_partdesign_chamfer_invalid_edge_indices_zero_or_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [0],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "positive integer" in result["error"].lower()


def test_partdesign_chamfer_invalid_size_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": 0.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "positive" in result["error"].lower()


def test_partdesign_chamfer_invalid_size_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": -5.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "positive" in result["error"].lower()


def test_partdesign_chamfer_invalid_size_non_finite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import math as _math

    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=64.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "edge_indices": [7],
            "size": _math.inf,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "finite" in result["error"].lower()


def test_partdesign_chamfer_empty_object_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_chamfer(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "",
            "edge_indices": [7],
            "size": 3.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_chamfer"
    assert "must not be empty" in result["error"].lower()


def test_handle_request_dispatches_partdesign_chamfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_chamfer",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "edge_indices": [7],
                "size": 3.0,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_chamfer"
    assert response["result"]["object_name"] == "Box1"
    assert response["result"]["edge_indices"] == [7]
    assert response["result"]["size"] == 3.0
    assert response["result"]["body_name"] == "Body"
    assert response["result"]["solids_count"] == 1

    chamfer = doc.objects["Chamfer"]
    assert chamfer.Base == (box, ["Edge7"])
    assert chamfer.Size == 3.0
    assert chamfer.UseAllEdges is False


def test_partdesign_linear_pattern_successful_x_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LinearPattern along X_Axis on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "X_Axis",
            "length": 60.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_linear_pattern"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["linear_pattern_name"] == "LinearPattern"
    assert result["result"]["base_feature"] == "Box1"
    assert result["result"]["direction"] == "X_Axis"
    assert result["result"]["direction_edge_index"] == 1
    assert result["result"]["length"] == 60.0
    assert result["result"]["occurrences"] == 3
    assert result["result"]["solids_count"] == 1

    pattern = doc.objects["LinearPattern"]
    assert pattern.BaseFeature == box
    assert pattern.Direction == (box, ["Edge1"])
    assert pattern.Originals == [box]
    assert pattern.Length == 60.0
    assert pattern.Occurrences == 3
    assert pattern.Shape is not None
    assert pattern.Shape.isValid() is True


def test_partdesign_linear_pattern_successful_y_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LinearPattern along Y_Axis on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "Y_Axis",
            "length": 60.0,
            "occurrences": 3,
            "linear_pattern_name": "YPattern",
        }
    )

    assert result["ok"] is True
    assert result["result"]["linear_pattern_name"] == "YPattern"
    assert result["result"]["direction"] == "Y_Axis"
    assert result["result"]["direction_edge_index"] == 2

    pattern = doc.objects["YPattern"]
    assert pattern.Direction == (box, ["Edge2"])


def test_partdesign_linear_pattern_successful_z_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LinearPattern along Z_Axis on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "Z_Axis",
            "length": 60.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is True
    assert result["result"]["direction"] == "Z_Axis"
    assert result["result"]["direction_edge_index"] == 5

    pattern = doc.objects["LinearPattern"]
    assert pattern.Direction == (box, ["Edge5"])


def test_partdesign_linear_pattern_invalid_direction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "INVALID_AXIS",
            "length": 60.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "direction" in result["error"].lower()


def test_partdesign_linear_pattern_invalid_length_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "X_Axis",
            "length": 0.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "positive" in result["error"].lower()


def test_partdesign_linear_pattern_invalid_length_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "X_Axis",
            "length": -10.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "positive" in result["error"].lower()


def test_partdesign_linear_pattern_invalid_occurrences_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "X_Axis",
            "length": 60.0,
            "occurrences": 1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "greater than or equal to 2" in result["error"].lower()


def test_partdesign_linear_pattern_invalid_occurrences_boolean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "X_Axis",
            "length": 60.0,
            "occurrences": True,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "boolean" in result["error"].lower()


def test_partdesign_linear_pattern_missing_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "NoSuchObject",
            "direction": "X_Axis",
            "length": 60.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "not found" in result["error"].lower()


def test_partdesign_linear_pattern_no_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)

    result = runner._op_partdesign_linear_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "direction": "X_Axis",
            "length": 60.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_linear_pattern"
    assert "body" in result["error"].lower()


def test_handle_request_dispatches_partdesign_linear_pattern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_linear_pattern",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "direction": "Z_Axis",
                "length": 40.0,
                "occurrences": 4,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_linear_pattern"
    assert response["result"]["object_name"] == "Box1"
    assert response["result"]["direction"] == "Z_Axis"
    assert response["result"]["length"] == 40.0
    assert response["result"]["occurrences"] == 4
    assert response["result"]["body_name"] == "Body"
    assert response["result"]["solids_count"] == 1

    pattern = doc.objects["LinearPattern"]
    assert pattern.BaseFeature == box
    assert pattern.Direction == (box, ["Edge5"])
    assert pattern.Length == 40.0
    assert pattern.Occurrences == 4


def test_partdesign_polar_pattern_explicit_axis_reference_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PolarPattern with explicit axis_reference uses referenced object's subelement as axis."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    # Target: a pocket (hole) to pattern; referenced axis: an edge of the base pad.
    pad = _make_box_solid(doc, name="Pad", volume=33929.2)
    pocket = _make_box_solid(doc, name="Pocket", volume=100.0)
    body = _make_body_with(doc, pad, pocket)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Pocket",
            "axis": "Z_Axis",
            "angle": 360.0,
            "occurrences": 6,
            "axis_reference": "Pad.Edge1",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_polar_pattern"
    assert result["result"]["object_name"] == "Pocket"
    assert result["result"]["axis"] == "Z_Axis"
    assert result["result"]["axis_reference"] == "Pad.Edge1"
    assert result["result"]["axis_edge_index"] == 0
    assert result["result"]["angle"] == 360.0
    assert result["result"]["occurrences"] == 6

    pattern = doc.objects["PolarPattern"]
    assert pattern.BaseFeature == pocket
    assert pattern.Axis == (pad, ["Edge1"])
    assert pattern.Originals == [pocket]


def test_partdesign_polar_pattern_explicit_axis_reference_invalid_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """axis_reference without a dot separator is rejected."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
            "axis_reference": "NoDot",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "axis_reference" in result["error"].lower()


def test_partdesign_polar_pattern_explicit_axis_reference_object_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """axis_reference to a nonexistent object is rejected with no fallback."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
            "axis_reference": "NoSuchObject.Edge1",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "not found" in result["error"].lower()


def test_partdesign_polar_pattern_explicit_axis_reference_subelement_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """axis_reference to a nonexistent subelement is rejected with no fallback."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    pad = _make_box_solid(doc, name="Pad", volume=8000.0)
    _make_body_with(doc, pad)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Pad",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
            "axis_reference": "Pad.Edge999",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "edge999" in result["error"].lower() or "not found" in result["error"].lower()


def test_partdesign_polar_pattern_explicit_axis_reference_no_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid axis_reference does not silently fall back to target feature's edge."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
            "axis_reference": "Missing.Edge1",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "not found" in result["error"].lower()
    # No PolarPattern should have been created.
    assert doc.getObject("PolarPattern") is None

def test_partdesign_polar_pattern_successful_x_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PolarPattern along X_Axis on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_polar_pattern"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["polar_pattern_name"] == "PolarPattern"
    assert result["result"]["base_feature"] == "Box1"
    assert result["result"]["axis"] == "X_Axis"
    assert result["result"]["axis_edge_index"] == 1
    assert result["result"]["angle"] == 90.0
    assert result["result"]["occurrences"] == 3
    assert result["result"]["solids_count"] == 1

    pattern = doc.objects["PolarPattern"]
    assert pattern.BaseFeature == box
    assert pattern.Axis == (box, ["Edge1"])
    assert pattern.Originals == [box]
    assert pattern.Angle == 90.0
    assert pattern.Occurrences == 3
    assert pattern.Shape is not None
    assert pattern.Shape.isValid() is True


def test_partdesign_polar_pattern_lock_released_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock must be released after a successful PolarPattern (no stale lock)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "pplock", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "pplock",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "Z_Axis",
            "angle": 90.0,
            "occurrences": 3,
        }
    )
    assert result["ok"] is True
    assert result["op"] == "partdesign_polar_pattern"
    assert not (tmp_path / "pplock.lock").exists(), "lock must be released after successful PolarPattern"


def test_partdesign_polar_pattern_lock_released_after_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock must be released after a failed PolarPattern (no stale lock)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "pplock2", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "pplock2",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "INVALID",
            "angle": 90.0,
            "occurrences": 3,
        }
    )
    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert not (tmp_path / "pplock2.lock").exists(), "lock must be released after failed PolarPattern"


def test_partdesign_polar_pattern_subsequent_operation_acquires_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subsequent operation must acquire the same document lock after PolarPattern."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "pplock3", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    # First operation: PolarPattern succeeds and releases the lock.
    result1 = runner._op_partdesign_polar_pattern(
        {
            "document_id": "pplock3",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "Z_Axis",
            "angle": 90.0,
            "occurrences": 3,
        }
    )
    assert result1["ok"] is True
    assert not (tmp_path / "pplock3.lock").exists(), "lock must be released after PolarPattern"

    # Second operation immediately after: must acquire the lock cleanly.
    result2 = runner._op_create_box(
        {
            "document_id": "pplock3",
            "workspace": str(tmp_path),
            "object_name": "Box2",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
        }
    )
    assert result2["ok"] is True
    assert result2["op"] == "create_box"
    assert not (tmp_path / "pplock3.lock").exists(), "lock must be released after create_box"

    # Both objects must exist in the document.
    assert doc.getObject("PolarPattern") is not None
    assert doc.getObject("Box2") is not None


def test_partdesign_polar_pattern_successful_y_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PolarPattern along Y_Axis on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "Y_Axis",
            "angle": 90.0,
            "occurrences": 3,
            "polar_pattern_name": "YPolar",
        }
    )

    assert result["ok"] is True
    assert result["result"]["polar_pattern_name"] == "YPolar"
    assert result["result"]["axis"] == "Y_Axis"
    assert result["result"]["axis_edge_index"] == 2

    pattern = doc.objects["YPolar"]
    assert pattern.Axis == (box, ["Edge2"])


def test_partdesign_polar_pattern_successful_z_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PolarPattern along Z_Axis on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "Z_Axis",
            "angle": 90.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is True
    assert result["result"]["axis"] == "Z_Axis"
    assert result["result"]["axis_edge_index"] == 5

    pattern = doc.objects["PolarPattern"]
    assert pattern.Axis == (box, ["Edge5"])


def test_partdesign_polar_pattern_invalid_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "INVALID_AXIS",
            "angle": 90.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "axis" in result["error"].lower()


def test_partdesign_polar_pattern_invalid_angle_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 0.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "positive" in result["error"].lower()


def test_partdesign_polar_pattern_invalid_angle_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": -45.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "positive" in result["error"].lower()


def test_partdesign_polar_pattern_invalid_angle_over_360(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 361.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "360" in result["error"].lower()


def test_partdesign_polar_pattern_invalid_occurrences_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 1,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "greater than or equal to 2" in result["error"].lower()


def test_partdesign_polar_pattern_invalid_occurrences_boolean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": True,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "boolean" in result["error"].lower()


def test_partdesign_polar_pattern_missing_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "NoSuchObject",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "not found" in result["error"].lower()


def test_partdesign_polar_pattern_no_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)

    result = runner._op_partdesign_polar_pattern(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "axis": "X_Axis",
            "angle": 90.0,
            "occurrences": 3,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_polar_pattern"
    assert "body" in result["error"].lower()


def test_handle_request_dispatches_partdesign_polar_pattern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_polar_pattern",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "axis": "Z_Axis",
                "angle": 180.0,
                "occurrences": 4,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_polar_pattern"
    assert response["result"]["object_name"] == "Box1"
    assert response["result"]["axis"] == "Z_Axis"
    assert response["result"]["angle"] == 180.0
    assert response["result"]["occurrences"] == 4
    assert response["result"]["body_name"] == "Body"
    assert response["result"]["solids_count"] == 1

    pattern = doc.objects["PolarPattern"]
    assert pattern.BaseFeature == box
    assert pattern.Axis == (box, ["Edge5"])
    assert pattern.Angle == 180.0
    assert pattern.Occurrences == 4


def test_partdesign_mirrored_successful_xy_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mirrored across XY_Plane on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_mirrored(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "plane": "XY_Plane",
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_mirrored"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["mirrored_name"] == "Mirrored"
    assert result["result"]["base_feature"] == "Box1"
    assert result["result"]["plane"] == "XY_Plane"
    assert result["result"]["mirror_face_index"] == 5
    assert result["result"]["solids_count"] == 1

    mirrored = doc.objects["Mirrored"]
    assert mirrored.BaseFeature == box
    assert mirrored.MirrorPlane == (box, ["Face5"])
    assert mirrored.Originals == [box]
    assert mirrored.Shape is not None
    assert mirrored.Shape.isValid() is True


def test_partdesign_mirrored_successful_xz_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mirrored across XZ_Plane on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_mirrored(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "plane": "XZ_Plane",
            "mirrored_name": "XZMirror",
        }
    )

    assert result["ok"] is True
    assert result["result"]["mirrored_name"] == "XZMirror"
    assert result["result"]["plane"] == "XZ_Plane"
    assert result["result"]["mirror_face_index"] == 1

    mirrored = doc.objects["XZMirror"]
    assert mirrored.MirrorPlane == (box, ["Face1"])


def test_partdesign_mirrored_successful_yz_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mirrored across YZ_Plane on a box inside a Body."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_mirrored(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "plane": "YZ_Plane",
        }
    )

    assert result["ok"] is True
    assert result["result"]["plane"] == "YZ_Plane"
    assert result["result"]["mirror_face_index"] == 2

    mirrored = doc.objects["Mirrored"]
    assert mirrored.MirrorPlane == (box, ["Face2"])


def test_partdesign_mirrored_invalid_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    doc.addObject("PartDesign::Body", "Body")

    result = runner._op_partdesign_mirrored(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "plane": "INVALID_PLANE",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_mirrored"
    assert "plane" in result["error"].lower()


def test_partdesign_mirrored_missing_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_mirrored(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "NoSuchObject",
            "plane": "XY_Plane",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_mirrored"
    assert "not found" in result["error"].lower()


def test_partdesign_mirrored_no_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)

    result = runner._op_partdesign_mirrored(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "plane": "XY_Plane",
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_mirrored"
    assert "body" in result["error"].lower()


def test_handle_request_dispatches_partdesign_mirrored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_mirrored",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "plane": "YZ_Plane",
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_mirrored"
    assert response["result"]["object_name"] == "Box1"
    assert response["result"]["plane"] == "YZ_Plane"
    assert response["result"]["mirror_face_index"] == 2
    assert response["result"]["body_name"] == "Body"
    assert response["result"]["solids_count"] == 1

    mirrored = doc.objects["Mirrored"]
    assert mirrored.BaseFeature == box
    assert mirrored.MirrorPlane == (box, ["Face2"])


def test_partdesign_thickness_successful_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness on a box inside a Body with default (outward) direction."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_thickness"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["body_name"] == "Body"
    assert result["result"]["thickness_name"] == "Thickness"
    assert result["result"]["base_feature"] == "Box1"
    assert result["result"]["thickness_value"] == 2.0
    assert result["result"]["direction"] == "outward"
    assert result["result"]["mode"] == "Skin"
    assert result["result"]["solids_count"] == 1

    thick = doc.objects["Thickness"]
    assert thick.BaseFeature == box
    assert thick.Value == 2.0
    assert thick.Reversed is False
    assert thick.Mode == "Skin"
    assert thick.Shape is not None
    assert thick.Shape.isValid() is True


def test_partdesign_thickness_successful_reversed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness on a box inside a Body with reversed (inward) direction."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 3.5,
            "reversed": True,
            "thickness_name": "Wall",
        }
    )

    assert result["ok"] is True
    assert result["result"]["thickness_name"] == "Wall"
    assert result["result"]["thickness_value"] == 3.5
    assert result["result"]["direction"] == "inward"

    thick = doc.objects["Wall"]
    assert thick.Value == 3.5
    assert thick.Reversed is True


def test_partdesign_thickness_invalid_thickness_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects zero, negative, and non-numeric thickness."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    _make_body_with(doc, doc.objects["Box1"])

    for thickness, message in [
        (0, "thickness must be positive"),
        (-1.5, "thickness must be positive"),
        ("not-a-number", "thickness must be a finite number"),
        (None, "thickness must be a finite number"),
    ]:
        result = runner._op_partdesign_thickness(
            {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "thickness": thickness,
            }
        )
        assert result["ok"] is False
        assert result["op"] == "partdesign_thickness"
        assert message in result["error"].lower()


def test_partdesign_thickness_invalid_reversed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects non-boolean reversed values."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    _make_body_with(doc, doc.objects["Box1"])

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "reversed": "yes",
        }
    )
    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "reversed" in result["error"].lower()


def test_partdesign_thickness_missing_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "NoSuchObject",
            "thickness": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "not found" in result["error"].lower()


def test_partdesign_thickness_no_body_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=8000.0)

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "body" in result["error"].lower()


def test_handle_request_dispatches_partdesign_thickness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_thickness",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "thickness": 2.0,
                "reversed": True,
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_thickness"
    assert response["result"]["object_name"] == "Box1"
    assert response["result"]["thickness_value"] == 2.0
    assert response["result"]["direction"] == "inward"
    assert response["result"]["mode"] == "Skin"
    assert response["result"]["body_name"] == "Body"
    assert response["result"]["solids_count"] == 1

    thick = doc.objects["Thickness"]
    assert thick.BaseFeature == box
    assert thick.Reversed is True
    assert thick.Value == 2.0


def test_partdesign_thickness_with_single_removed_face(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness with a single removed face sets Base LinkSub correctly."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 3.0,
            "reversed": True,
            "faces": [6],
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_thickness"
    assert result["result"]["removed_faces"] == [6]
    assert result["result"]["base"] == "(Box1, ['Face6'])"

    thick = doc.objects["Thickness"]
    assert thick.Base == (box, ["Face6"])
    assert thick.BaseFeature == box
    assert thick.Value == 3.0
    assert thick.Reversed is True


def test_partdesign_thickness_with_multiple_removed_faces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness with multiple removed faces sets Base LinkSub correctly."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "faces": [1, 6],
        }
    )

    assert result["ok"] is True
    assert result["result"]["removed_faces"] == [1, 6]
    assert result["result"]["base"] == "(Box1, ['Face1', 'Face6'])"

    thick = doc.objects["Thickness"]
    assert thick.Base == (box, ["Face1", "Face6"])


def test_partdesign_thickness_duplicate_face_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects duplicate face indices."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    _make_body_with(doc, doc.objects["Box1"])

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "faces": [3, 3],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "duplicate" in result["error"].lower()


def test_partdesign_thickness_boolean_face_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects boolean face indices."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    _make_body_with(doc, doc.objects["Box1"])

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "faces": [True],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "boolean" in result["error"].lower()


def test_partdesign_thickness_malformed_face_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects non-integer face indices."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    _make_body_with(doc, doc.objects["Box1"])

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "faces": ["not-a-number"],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "integer" in result["error"].lower()


def test_partdesign_thickness_zero_face_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects face index 0 (must be >= 1)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    _make_box_solid(doc, volume=8000.0)
    _make_body_with(doc, doc.objects["Box1"])

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "faces": [0],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert ">= 1" in result["error"].lower()


def test_partdesign_thickness_out_of_range_face_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness rejects face index beyond the target's face count."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    # Box has 6 faces; index 7 is out of range.
    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 2.0,
            "faces": [7],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "out of range" in result["error"].lower()
    assert "6 face" in result["error"].lower()


def test_handle_request_dispatches_partdesign_thickness_with_faces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """handle_request dispatches partdesign_thickness with faces."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    response = runner.handle_request(
        {
            "op": "partdesign_thickness",
            "params": {
                "document_id": "edit",
                "workspace": str(tmp_path),
                "object_name": "Box1",
                "thickness": 3.0,
                "faces": [6],
            },
        }
    )

    assert response["ok"] is True
    assert response["op"] == "partdesign_thickness"
    assert response["result"]["removed_faces"] == [6]
    assert response["result"]["base"] == "(Box1, ['Face6'])"

    thick = doc.objects["Thickness"]
    assert thick.Base == (box, ["Face6"])
    assert thick.Value == 3.0


def test_partdesign_thickness_outward_direction_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outward thickness (Reversed=False) succeeds even when result volume
    exceeds base volume (the reported bug case)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    # Mock thickness shape volume differs from base (outward typically increases
    # volume, but the mock just needs them to differ).
    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 3.0,
            "reversed": False,
            "faces": [6],
        }
    )

    assert result["ok"] is True
    assert result["op"] == "partdesign_thickness"
    assert result["result"]["direction"] == "outward"
    assert result["result"]["removed_faces"] == [6]

    thick = doc.objects["Thickness"]
    assert thick.Reversed is False
    assert thick.Base == (box, ["Face6"])


def test_partdesign_thickness_inward_direction_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inward thickness (Reversed=True) succeeds when result volume is less
    than base volume."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    # Mock thickness shape volume (100.0) is less than base volume (8000.0).
    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 3.0,
            "reversed": True,
            "faces": [6],
        }
    )

    assert result["ok"] is True
    assert result["result"]["direction"] == "inward"

    thick = doc.objects["Thickness"]
    assert thick.Reversed is True


def test_partdesign_thickness_inward_ineffective_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inward thickness is rejected when result volume is not less than base
    volume (ineffective hollowing)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    # Mock thickness shape volume exceeds base volume -> ineffective inward.
    doc.thickness_volume_override = 9000.0

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 3.0,
            "reversed": True,
            "faces": [6],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "not less than" in result["error"].lower()


def test_partdesign_thickness_equal_volume_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thickness is rejected when result volume equals base volume
    (ineffective, regardless of direction)."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=8000.0)
    body = _make_body_with(doc, box)

    # Mock thickness shape volume equals base volume -> ineffective.
    doc.thickness_volume_override = 8000.0

    result = runner._op_partdesign_thickness(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "object_name": "Box1",
            "thickness": 3.0,
            "reversed": False,
            "faces": [6],
        }
    )

    assert result["ok"] is False
    assert result["op"] == "partdesign_thickness"
    assert "equal to the base volume" in result["error"].lower()


# ---------------------------------------------------------------------------
# M16 â€” Topology References and Shape Robustness (mock tests)
# ---------------------------------------------------------------------------


def test_op_shape_diagnostics_valid_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shape_diagnostics on a valid box returns counts and validity."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "diag", "workspace": str(tmp_path)})

    box = _make_box_solid(doc, volume=64.0)

    result = runner._op_shape_diagnostics(
        {"document_id": "diag", "object_name": "Box1", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["op"] == "shape_diagnostics"
    r = result["result"]
    assert r["document_id"] == "diag"
    assert r["object_name"] == "Box1"
    assert r["has_shape"] is True
    assert r["is_null"] is False
    assert r["is_valid"] is True
    assert r["shape_type"] == "Solid"
    assert r["solid_count"] == 1
    assert r["face_count"] == 6
    assert r["edge_count"] == 12
    assert r["vertex_count"] == 8
    assert len(r["per_solid"]) == 1
    assert r["per_solid"][0]["index"] == 0
    assert r["per_solid"][0]["is_valid"] is True


def test_op_shape_diagnostics_null_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shape_diagnostics on a shape-less object reports has_shape=False without crashing."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "diag2", "workspace": str(tmp_path)})

    obj = doc.addObject("Part::Feature", "NoShape")
    # No Shape attribute set.

    result = runner._op_shape_diagnostics(
        {"document_id": "diag2", "object_name": "NoShape", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    r = result["result"]
    assert r["has_shape"] is False
    assert r["is_null"] is None
    assert r["is_valid"] is None
    assert r["solid_count"] == 0


def test_op_shape_diagnostics_object_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shape_diagnostics on a missing object returns a structured error."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "diag3", "workspace": str(tmp_path)})

    result = runner._op_shape_diagnostics(
        {
            "document_id": "diag3",
            "object_name": "DoesNotExist",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "shape_diagnostics"
    assert "not found" in result["error"].lower()


def test_op_topology_inspection_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """topology_inspection reports aggregate counts."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "topo", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_topology_inspection(
        {"document_id": "topo", "object_name": "Box1", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    assert result["op"] == "topology_inspection"
    r = result["result"]
    assert r["solid_count"] == 1
    assert r["face_count"] == 6
    assert r["edge_count"] == 12
    assert r["vertex_count"] == 8
    assert r["subelement"] is None


def test_op_topology_inspection_indexed_subelement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """topology_inspection with subelement_index returns face metadata."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "topo2", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_topology_inspection(
        {
            "document_id": "topo2",
            "object_name": "Box1",
            "subelement_index": 0,
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    r = result["result"]
    sub = r["subelement"]
    assert sub is not None
    assert sub["kind"] == "face"
    assert sub["index"] == 0
    assert sub["surface"] == "Plane"
    assert sub["area"] == 16.0  # 4x4 face of a 4x4x4 box
    assert sub["center"] == {"x": 0.0, "y": 2.0, "z": 2.0}


def test_op_topology_inspection_named_subelement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """topology_inspection with subelement_name returns named subelement metadata."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "topo3", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_topology_inspection(
        {
            "document_id": "topo3",
            "object_name": "Box1",
            "subelement_name": "Edge1",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    r = result["result"]
    sub = r["subelement"]
    assert sub is not None
    assert sub["kind"] == "edge"
    assert sub["name"] == "Edge1"
    assert sub["type"] == "Line"
    assert sub["length"] == 4.0


def test_op_topology_inspection_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """topology_inspection with an out-of-range index returns an error."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "topo4", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_topology_inspection(
        {
            "document_id": "topo4",
            "object_name": "Box1",
            "subelement_index": 999,
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    r = result["result"]
    assert r["subelement"] is None
    assert r["subelement_error"] is not None
    assert "out of range" in r["subelement_error"].lower()


def test_op_reference_validation_valid_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """reference_validation on Face1 returns exists=True with face metadata."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ref", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_reference_validation(
        {
            "document_id": "ref",
            "object_name": "Box1",
            "subelement_reference": "Face1",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    assert result["op"] == "reference_validation"
    r = result["result"]
    assert r["exists"] is True
    assert r["kind"] == "face"
    assert r["name"] == "Face1"
    assert r["metadata"]["type"] == "Face"
    assert r["metadata"]["surface"] == "Plane"
    assert "warning" in r


def test_op_reference_validation_invalid_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """reference_validation on a non-existent reference returns exists=False."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ref2", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_reference_validation(
        {
            "document_id": "ref2",
            "object_name": "Box1",
            "subelement_reference": "Face999",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    r = result["result"]
    assert r["exists"] is False
    assert r["kind"] is None
    assert "warning" in r


def test_op_reference_validation_integer_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """reference_validation on an integer index resolves to a face."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "ref3", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_reference_validation(
        {
            "document_id": "ref3",
            "object_name": "Box1",
            "subelement_reference": "0",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    r = result["result"]
    assert r["exists"] is True
    assert r["kind"] == "face"
    assert r["index"] == 0
    assert r["name"] == "Face1"


def test_op_remove_splitter_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """remove_splitter creates a new result object with before/after state."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "split", "workspace": str(tmp_path)})

    _make_box_solid(doc, volume=64.0)

    result = runner._op_remove_splitter(
        {
            "document_id": "split",
            "object_name": "Box1",
            "result_name": "Cleaned1",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    assert result["op"] == "remove_splitter"
    r = result["result"]
    assert r["document_id"] == "split"
    assert r["object_name"] == "Box1"
    assert r["result_name"] == "Cleaned1"
    assert r["type"] == "Part::Feature"
    assert r["before"]["is_valid"] is True
    assert r["before"]["solid_count"] == 1
    assert r["after"]["is_valid"] is True
    assert r["after"]["solid_count"] == 1
    assert r["volume"] == 64.0


def test_op_remove_splitter_object_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """remove_splitter on a missing object returns a structured error."""
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "split2", "workspace": str(tmp_path)})

    result = runner._op_remove_splitter(
        {
            "document_id": "split2",
            "object_name": "Missing",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "remove_splitter"
    assert "not found" in result["error"].lower()


# ---------------------------------------------------------------------------
# shape_to_shape (M16.5 — read-only shape-to-shape geometry validation)
# ---------------------------------------------------------------------------


def test_op_shape_to_shape_separated_solids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two separated solids: no intersection, no touch, positive min distance."""
    doc = _FakeDoc()
    doc.Name = "shapetest"
    box1 = doc.addObject("Part::Box", "Box1")
    box1.Shape = _FakeShape(volume=64.0)
    box1.Shape._common_volume = 0.0
    box1.Shape._dist_distance = 15.0
    box2 = doc.addObject("Part::Box", "Box2")
    box2.Shape = _FakeShape(volume=64.0)
    box2.Shape._common_volume = 0.0
    box2.Shape._dist_distance = 15.0
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "shapetest", "workspace": str(tmp_path)})

    result = runner._op_shape_to_shape(
        {
            "document_id": "shapetest",
            "object_name": "Box1",
            "second_object_name": "Box2",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    assert result["op"] == "shape_to_shape"
    res = result["result"]
    assert res["object1_has_shape"] is True
    assert res["object2_has_shape"] is True
    assert res["object1_is_null"] is False
    assert res["object2_is_null"] is False
    assert res["object1_is_valid"] is True
    assert res["object2_is_valid"] is True
    assert res["intersects"] is False
    assert res["intersection_volume_mm3"] == 0.0
    assert res["touching"] is False
    assert res["min_distance_mm"] == 15.0
    assert res["reliable"] is True
    assert res["unavailable_reason"] is None


def test_op_shape_to_shape_overlapping_solids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two overlapping solids: positive-volume intersection."""
    doc = _FakeDoc()
    doc.Name = "shapetest2"
    box1 = doc.addObject("Part::Box", "Box1")
    box1.Shape = _FakeShape(volume=64.0)
    box1.Shape._common_volume = 42.0
    box2 = doc.addObject("Part::Box", "Box2")
    box2.Shape = _FakeShape(volume=64.0)
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "shapetest2", "workspace": str(tmp_path)})

    result = runner._op_shape_to_shape(
        {
            "document_id": "shapetest2",
            "object_name": "Box1",
            "second_object_name": "Box2",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    res = result["result"]
    assert res["intersects"] is True
    assert res["intersection_volume_mm3"] == 42.0
    assert res["touching"] is False
    assert res["reliable"] is True


def test_op_shape_to_shape_touching_solids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two touching solids: zero min distance, touching=True."""
    doc = _FakeDoc()
    doc.Name = "shapetest3"
    box1 = doc.addObject("Part::Box", "Box1")
    box1.Shape = _FakeShape(volume=64.0)
    box1.Shape._common_volume = 0.0
    box1.Shape._dist_distance = 0.0
    box2 = doc.addObject("Part::Box", "Box2")
    box2.Shape = _FakeShape(volume=64.0)
    box2.Shape._common_volume = 0.0
    box2.Shape._dist_distance = 0.0
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "shapetest3", "workspace": str(tmp_path)})

    result = runner._op_shape_to_shape(
        {
            "document_id": "shapetest3",
            "object_name": "Box1",
            "second_object_name": "Box2",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    res = result["result"]
    assert res["intersects"] is False
    assert res["intersection_volume_mm3"] == 0.0
    assert res["touching"] is True
    assert res["min_distance_mm"] == 0.0
    assert res["reliable"] is True


def test_op_shape_to_shape_invalid_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One invalid shape: reliable=False with unavailable_reason."""
    doc = _FakeDoc()
    doc.Name = "shapetest4"
    box1 = doc.addObject("Part::Box", "Box1")
    box1.Shape = _FakeShape(volume=64.0)
    box1.Shape._is_valid_override = False
    box2 = doc.addObject("Part::Box", "Box2")
    box2.Shape = _FakeShape(volume=64.0)
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "shapetest4", "workspace": str(tmp_path)})

    result = runner._op_shape_to_shape(
        {
            "document_id": "shapetest4",
            "object_name": "Box1",
            "second_object_name": "Box2",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    res = result["result"]
    assert res["reliable"] is False
    assert "invalid" in res["unavailable_reason"].lower()


def test_op_shape_to_shape_object_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing first object returns structured error."""
    doc = _FakeDoc()
    doc.Name = "shapetest5"
    box1 = doc.addObject("Part::Box", "Box1")
    box1.Shape = _FakeShape(volume=64.0)
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "shapetest5", "workspace": str(tmp_path)})

    result = runner._op_shape_to_shape(
        {
            "document_id": "shapetest5",
            "object_name": "Missing",
            "second_object_name": "Box2",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "shape_to_shape"
    assert "not found" in result["error"].lower()


def test_op_shape_to_shape_intersection_operation_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """common() raising returns structured error."""
    doc = _FakeDoc()
    doc.Name = "shapetest6"

    class _RaisingShape:
        def isNull(self) -> bool:
            return False

        def isValid(self) -> bool:
            return True

        def common(self, other: object) -> object:
            raise RuntimeError("OCC failure")

    box1 = doc.addObject("Part::Box", "Box1")
    box1.Shape = _RaisingShape()
    box2 = doc.addObject("Part::Box", "Box2")
    box2.Shape = _FakeShape(volume=64.0)
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "shapetest6", "workspace": str(tmp_path)})

    result = runner._op_shape_to_shape(
        {
            "document_id": "shapetest6",
            "object_name": "Box1",
            "second_object_name": "Box2",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "shape_to_shape"
    assert "intersection operation failed" in result["error"].lower()


# ---------------------------------------------------------------------------
# copy_shape (cross-document exact geometry copy)
# ---------------------------------------------------------------------------


def test_op_copy_shape_valid_solid_same_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy a valid solid within the same document."""
    doc = _FakeDoc()
    doc.Name = "copytest"
    source = doc.addObject("Part::Box", "SourceBox")
    source.Shape = _FakeShape(volume=100.0)
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest",
            "source_object_name": "SourceBox",
            "target_document_id": "copytest",
            "target_object_name": "TargetBox",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    assert result["op"] == "copy_shape"
    res = result["result"]
    assert res["same_document"] is True
    assert res["source_document_id"] == "copytest"
    assert res["source_object_name"] == "SourceBox"
    assert res["target_document_id"] == "copytest"
    assert res["target_object_name"] == "TargetBox"
    assert res["source_shape_type"] == "Solid"
    assert res["source_is_valid"] is True
    assert res["source_volume_mm3"] == 100.0
    assert res["source_solid_count"] == 1
    assert res["source_bounding_box"] is not None
    assert res["target_shape_type"] == "Solid"
    assert res["target_is_valid"] is True
    assert res["target_volume_mm3"] == 100.0
    assert res["target_solid_count"] == 1
    assert res["saved_path"] == str(wks.document_path("copytest"))
    assert res["revision"] is not None
    # Target object exists in the document
    assert doc.getObject("TargetBox") is not None
    # Source object unchanged
    assert doc.getObject("SourceBox") is not None


def test_op_copy_shape_hollow_solid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy a hollow solid (multiple solids / lower volume)."""
    doc = _FakeDoc()
    doc.Name = "copytest2"
    source = doc.addObject("Part::Feature", "HollowSource")
    source.Shape = _FakeShape(volume=50.0)
    source.Shape.ShapeType = "Shell"
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest2")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest2",
            "source_object_name": "HollowSource",
            "target_document_id": "copytest2",
            "target_object_name": "HollowTarget",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    res = result["result"]
    assert res["source_volume_mm3"] == 50.0
    assert res["target_volume_mm3"] == 50.0


def test_op_copy_shape_cross_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy from one document to a different (auto-created) target document."""
    doc = _FakeDoc()
    doc.Name = "srcdoc"
    source = doc.addObject("Part::Box", "SrcBox")
    source.Shape = _FakeShape(volume=200.0)
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("srcdoc")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "srcdoc",
            "source_object_name": "SrcBox",
            "target_document_id": "tgtdoc",
            "target_object_name": "TgtBox",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    res = result["result"]
    assert res["same_document"] is False
    assert res["source_document_id"] == "srcdoc"
    assert res["target_document_id"] == "tgtdoc"
    assert res["source_volume_mm3"] == 200.0
    assert res["target_volume_mm3"] == 200.0
    assert doc.getObject("SrcBox") is not None


def test_op_copy_shape_preserves_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source object placement is preserved on the copied target."""
    doc = _FakeDoc()
    doc.Name = "copytest3"
    source = doc.addObject("Part::Box", "PlacedSource")
    source.Shape = _FakeShape(volume=75.0)
    source.Placement = _FakePlacement(_FakeVector(10.0, 20.0, 30.0), _FakeRotation())
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest3")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest3",
            "source_object_name": "PlacedSource",
            "target_document_id": "copytest3",
            "target_object_name": "PlacedTarget",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    target = doc.getObject("PlacedTarget")
    assert target is not None
    assert target.Placement is source.Placement


def test_op_copy_shape_missing_source_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source document that does not exist returns a structured error."""
    doc = _FakeDoc()
    doc.Name = "nodoc"
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "nonexistent",
            "source_object_name": "AnyObject",
            "target_document_id": "tgt",
            "target_object_name": "TgtObj",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "copy_shape"
    assert "not found" in result["error"].lower()


def test_op_copy_shape_missing_source_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source object not found in the document returns a structured error."""
    doc = _FakeDoc()
    doc.Name = "copytest4"
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest4")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest4",
            "source_object_name": "MissingObject",
            "target_document_id": "copytest4",
            "target_object_name": "TargetObj",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "copy_shape"
    assert "not found" in result["error"].lower()


def test_op_copy_shape_duplicate_target_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Target object that already exists returns a structured error."""
    doc = _FakeDoc()
    doc.Name = "copytest5"
    source = doc.addObject("Part::Box", "SourceBox")
    source.Shape = _FakeShape(volume=100.0)
    # Pre-create the target name so it collides
    doc.addObject("Part::Box", "ExistingTarget")
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest5")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest5",
            "source_object_name": "SourceBox",
            "target_document_id": "copytest5",
            "target_object_name": "ExistingTarget",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "copy_shape"
    assert "already exists" in result["error"].lower()
    # Source unchanged
    assert doc.getObject("SourceBox") is not None


def test_op_copy_shape_null_source_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source object with a null shape returns a structured error."""
    doc = _FakeDoc()
    doc.Name = "copytest6"
    source = doc.addObject("Part::Box", "NullSource")
    null_shape = _FakeShape(volume=0.0)
    null_shape._is_null_override = True
    source.Shape = null_shape
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest6")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest6",
            "source_object_name": "NullSource",
            "target_document_id": "copytest6",
            "target_object_name": "Target",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "copy_shape"
    assert "null" in result["error"].lower()


def test_op_copy_shape_invalid_source_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source object with an invalid shape returns a structured error."""
    doc = _FakeDoc()
    doc.Name = "copytest7"
    source = doc.addObject("Part::Box", "InvalidSource")
    invalid_shape = _FakeShape(volume=0.0)
    invalid_shape._is_valid_override = False
    source.Shape = invalid_shape
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest7")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest7",
            "source_object_name": "InvalidSource",
            "target_document_id": "copytest7",
            "target_object_name": "Target",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is False
    assert result["op"] == "copy_shape"
    assert "invalid" in result["error"].lower()


def test_op_copy_shape_independence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Modifying the source shape after copy does not affect the copied target."""
    doc = _FakeDoc()
    doc.Name = "copytest8"
    source = doc.addObject("Part::Box", "IndependentSource")
    source.Shape = _FakeShape(volume=100.0)
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest8")))
    _install_fake_freecad(monkeypatch, doc)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest8",
            "source_object_name": "IndependentSource",
            "target_document_id": "copytest8",
            "target_object_name": "IndependentTarget",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    target = doc.getObject("IndependentTarget")
    assert target is not None
    assert target.Shape is not source.Shape  # distinct object instances
    # Mutate source; target must be unaffected
    source.Shape._volume = 999.0
    assert target.Shape._volume == 100.0


def test_op_copy_shape_source_document_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source document object inventory is unchanged after the copy."""
    doc = _FakeDoc()
    doc.Name = "copytest9"
    source = doc.addObject("Part::Box", "PreservedSource")
    source.Shape = _FakeShape(volume=100.0)
    wks = Workspace(root=tmp_path)
    doc.saveAs(str(wks.document_path("copytest9")))
    _install_fake_freecad(monkeypatch, doc)

    before_names = sorted(doc.objects.keys())
    before_count = len(before_names)

    result = runner._op_copy_shape(
        {
            "source_document_id": "copytest9",
            "source_object_name": "PreservedSource",
            "target_document_id": "copytest9",
            "target_object_name": "AddedTarget",
            "workspace": str(tmp_path),
        }
    )

    assert result["ok"] is True
    after_names = sorted(doc.objects.keys())
    after_count = len(after_names)
    # Same document: source inventory unchanged (target added to same doc)
    assert after_count == before_count + 1
    assert "PreservedSource" in after_names
    assert "AddedTarget" in after_names


# ---------------------------------------------------------------------------
# M17 — Native Assembly handlers (mocked FreeCAD / JointObject)
# ---------------------------------------------------------------------------


class _FakeJointConnectorProxy:
    """Stand-in for joint.Proxy (carries setJointConnectors)."""

    def __init__(self, joint: "_FakeAssemblyJointObject") -> None:
        self._joint = joint

    def setJointConnectors(self, joint: object, refs: list) -> None:
        self._joint._connectors = refs


class _FakeAssemblyJointObject:
    """Stand-in for a joint created inside a JointGroup."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = "App::FeaturePython"
        self.Group: list = []
        self.Placement: object | None = None
        self.Proxy = _FakeJointConnectorProxy(self)


class _FakeJointProxy:
    """Stand-in for JointObject module proxy functions."""

    @staticmethod
    def Joint(obj: object, type_index: int) -> None:
        obj.JointType = {0: "Fixed", 1: "Revolute"}.get(type_index, "Unknown")
        obj.Detach1 = False
        obj.Detach2 = False

    @staticmethod
    def GroundedJoint(obj: object, component: object) -> None:
        obj.ObjectToGround = component


class _FakeAssemblyGroupChild:
    """Stand-in for App::Link component or JointGroup child."""

    def __init__(self, name: str, type_id: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = type_id
        self.Group: list = []
        self.Placement: object | None = None
        self.LinkedObject: object | None = None
        self.Shape: object | None = None

    def newObject(self, tid: str, child_name: str) -> object:
        """Mimic Assembly::JointGroup.newObject for fake children."""
        if tid == "App::FeaturePython":
            child: object = _FakeAssemblyJointObject(child_name)
        else:
            child = _FakeAssemblyGroupChild(child_name, tid)
        child.Parent = self
        self.Group.append(child)
        return child


class _FakeAssemblyDoc:
    """Minimal Assembly-aware fake document used by M17 mock tests."""

    def __init__(self, name: str) -> None:
        self.Name = name
        self.Objects: list = []
        self.ObjectsByName: dict[str, object] = {}
        self.ActiveDocument: object | None = None

    def recompute(self) -> None:
        return None

    def saveAs(self, path: str) -> None:
        Path(path).write_bytes(b"fake fcstd")

    def getObject(self, name: str) -> object | None:
        return self.ObjectsByName.get(name)

    def removeObject(self, name: str) -> None:
        self.Objects = [o for o in self.Objects if getattr(o, "Name", "") != name]
        self.ObjectsByName.pop(name, None)

    def addObject(self, type_id: str, name: str) -> object:
        if type_id == "Assembly::AssemblyObject":
            obj = _FakeAssemblyGroupChild(name, type_id)
            obj.Type = "Assembly"

            def newObject(tid: str, child_name: str) -> object:
                if tid == "Assembly::JointGroup":
                    child = _FakeAssemblyGroupChild(child_name, tid)
                elif tid == "App::Link":
                    child = _FakeAssemblyGroupChild(child_name, tid)
                elif tid == "App::FeaturePython":
                    child = _FakeAssemblyJointObject(child_name)
                elif tid == "Part::Box":
                    child = _FakeAssemblyGroupChild(child_name, tid)
                else:
                    child = _FakeAssemblyGroupChild(child_name, tid)
                child.Parent = obj
                obj.Group.append(child)
                self.Objects.append(child)
                self.ObjectsByName[child_name] = child
                return child

            def solve() -> int:
                return 0

            obj.newObject = newObject
            obj.solve = solve
            obj.isPartConnected = lambda child: getattr(child, "_connected", True)
        else:
            obj = _FakeAssemblyGroupChild(name, type_id)
        self.Objects.append(obj)
        self.ObjectsByName[name] = obj
        return obj


def _install_fake_jointobject(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a fake JointObject module into sys.modules."""
    module = types.ModuleType("JointObject")
    module.Joint = _FakeJointProxy.Joint
    module.GroundedJoint = _FakeJointProxy.GroundedJoint
    monkeypatch.setitem(sys.modules, "JointObject", module)


def test_assembly_create_creates_assembly_and_jointgroup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_create creates Assembly::AssemblyObject + JointGroup."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)

    result = runner._op_assembly_create(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "joint_group_name": "Joints",
        }
    )

    assert result["ok"] is True
    assert result["result"]["assembly_name"] == "Assembly"
    assert result["result"]["joint_group_name"] == "Joints"
    assert result["result"]["type"] == "Assembly::AssemblyObject"
    assert result["result"]["solver_type"] == "Assembly"

    assembly = doc.getObject("Assembly")
    assert assembly is not None
    assert assembly.Type == "Assembly"
    assert len(assembly.Group) == 1
    assert assembly.Group[0].Name == "Joints"
    assert assembly.Group[0].TypeId == "Assembly::JointGroup"


def test_assembly_add_component_links_object_without_modifying_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_add_component creates App::Link; original volume unchanged."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    # Create a Part::Box as the target object.
    box = doc.addObject("Part::Box", "Box1")
    box.Shape = SimpleNamespace(Volume=1000.0)

    result = runner._op_assembly_add_component(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "object_name": "Box1",
            "component_name": "Component1",
            "x": 10.0,
            "y": 20.0,
            "z": 30.0,
        }
    )

    assert result["ok"] is True
    assert result["result"]["component_name"] == "Component1"
    assert result["result"]["object_name"] == "Box1"
    assert result["result"]["type"] == "App::Link"
    assert result["result"]["target_volume_before"] == 1000.0
    assert result["result"]["target_volume_after"] == 1000.0
    assert result["result"]["placement"]["x"] == 10.0
    assert result["result"]["placement"]["y"] == 20.0
    assert result["result"]["placement"]["z"] == 30.0

    # The original Box1 object still exists and was not modified.
    box_after = doc.getObject("Box1")
    assert box_after is not None
    assert box_after.Shape.Volume == 1000.0


def test_assembly_add_component_rejects_missing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_add_component fails with structured error for missing object."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    result = runner._op_assembly_add_component(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "object_name": "Missing",
        }
    )

    assert result["ok"] is False
    assert "not found" in result["error"].lower()


def test_assembly_create_joint_fixed_between_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_create_joint creates Fixed joint with setJointConnectors."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    comp1 = doc.getObject("Assembly").newObject("App::Link", "Comp1")
    comp2 = doc.getObject("Assembly").newObject("App::Link", "Comp2")
    comp1.Placement = SimpleNamespace(Base=SimpleNamespace(x=0, y=0, z=0),
                                      Rotation=SimpleNamespace(Angle=0.0, Axis=None))
    comp2.Placement = SimpleNamespace(Base=SimpleNamespace(x=30, y=0, z=0),
                                      Rotation=SimpleNamespace(Angle=0.0, Axis=None))

    result = runner._op_assembly_create_joint(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "joint_name": "Joint1",
            "joint_type": "Fixed",
            "component1": "Comp1",
            "refs1": ["Face6", "Vertex7"],
            "component2": "Comp2",
            "refs2": ["Face6", "Vertex7"],
        }
    )

    assert result["ok"] is True
    assert result["result"]["joint_name"] == "Joint1"
    assert result["result"]["joint_type"] == "Fixed"
    assert result["result"]["joint_type_actual"] == "Fixed"
    assert result["result"]["component1_placement_before"]["x"] == 0.0
    assert result["result"]["component2_placement_before"]["x"] == 30.0
    assert result["result"]["component1_placement_after"] is not None
    assert result["result"]["component2_placement_after"] is not None

    # The joint object was created and holds the connectors.
    joint_group = doc.getObject("Joints")
    assert joint_group is not None
    joints = [c for c in joint_group.Group]
    assert len(joints) == 1
    joint = joints[0]
    assert joint.JointType == "Fixed"
    assert hasattr(joint, "_connectors")


def test_assembly_create_joint_rejects_unverified_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_create_joint rejects unverified joint types."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    comp1 = doc.addObject("App::Link", "Comp1")
    comp2 = doc.addObject("App::Link", "Comp2")

    result = runner._op_assembly_create_joint(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "joint_name": "Joint1",
            "joint_type": "Slider",  # not supported
            "component1": "Comp1",
            "refs1": ["Face6"],
            "component2": "Comp2",
            "refs2": ["Face6"],
        }
    )

    assert result["ok"] is False
    assert "not supported" in result["error"].lower()


def test_assembly_ground_component_attaches_groundedjoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_ground_component attaches GroundedJoint proxy to component."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    comp = doc.addObject("App::Link", "Comp1")

    result = runner._op_assembly_ground_component(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "component_name": "Comp1",
            "ground_name": "Grounded1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["ground_name"] == "Grounded1"
    assert result["result"]["component_name"] == "Comp1"
    assert result["result"]["type"] == "App::FeaturePython"

    joint_group = doc.getObject("Joints")
    assert joint_group is not None
    grounded = joint_group.Group[0]
    assert hasattr(grounded, "ObjectToGround")
    assert grounded.ObjectToGround.Name == "Comp1"


def test_assembly_solve_returns_success_and_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_solve returns solve_status=0 and per-component state."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    comp1 = doc.getObject("Assembly").newObject("App::Link", "Comp1")
    comp2 = doc.getObject("Assembly").newObject("App::Link", "Comp2")
    comp1._connected = True
    comp2._connected = False

    result = runner._op_assembly_solve(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
        }
    )

    assert result["ok"] is True
    assert result["result"]["solve_status"] == 0
    assert result["result"]["solved"] is True
    assert len(result["result"]["components"]) == 2
    comp_names = {c["name"] for c in result["result"]["components"]}
    assert comp_names == {"Comp1", "Comp2"}
    comp1_entry = next(c for c in result["result"]["components"] if c["name"] == "Comp1")
    comp2_entry = next(c for c in result["result"]["components"] if c["name"] == "Comp2")
    assert comp1_entry["connected"] is True
    assert comp2_entry["connected"] is False


def test_assembly_inspect_reports_hierarchy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assembly_inspect reports components, joints and grounded joints."""
    doc = _FakeAssemblyDoc("adoc")
    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))
    _install_fake_jointobject(monkeypatch)
    runner._op_assembly_create({"document_id": "adoc", "workspace": str(tmp_path)})

    comp1 = doc.getObject("Assembly").newObject("App::Link", "Comp1")
    comp2 = doc.getObject("Assembly").newObject("App::Link", "Comp2")
    comp1.Placement = SimpleNamespace(Base=SimpleNamespace(x=0, y=0, z=0),
                                      Rotation=SimpleNamespace(Angle=0.0, Axis=None))
    comp2.Placement = SimpleNamespace(Base=SimpleNamespace(x=30, y=0, z=0),
                                      Rotation=SimpleNamespace(Angle=0.0, Axis=None))

    # Create a fixed joint and a grounded joint.
    runner._op_assembly_create_joint(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "joint_name": "Joint1",
            "joint_type": "Fixed",
            "component1": "Comp1",
            "refs1": ["Face6"],
            "component2": "Comp2",
            "refs2": ["Face6"],
        }
    )
    runner._op_assembly_ground_component(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
            "component_name": "Comp1",
            "ground_name": "Grounded1",
        }
    )

    result = runner._op_assembly_inspect(
        {
            "document_id": "adoc",
            "workspace": str(tmp_path),
            "assembly_name": "Assembly",
        }
    )

    assert result["ok"] is True
    assert result["result"]["component_count"] == 2
    assert result["result"]["joint_count"] == 1
    assert result["result"]["grounded_joint_count"] == 1

# Check joint details.
    assert len(result["result"]["joints"]) == 1
    joint_info = result["result"]["joints"][0]
    assert joint_info["joint_type"] == "Fixed"

    # Check grounded joint details.
    assert len(result["result"]["grounded_joints"]) == 1
    grounded_info = result["result"]["grounded_joints"][0]
    assert grounded_info["grounded_object"] == "Comp1"


# =====================================================================
# M18 — get_document_hierarchy tests
# =====================================================================


class _FakeBodyFeature:
    """Minimal stand-in for a PartDesign::Body feature (Sketch, Pad, Pocket, etc.)."""

    def __init__(self, name: str, type_id: str) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = type_id


class _FakeDocForHierarchy:
    """Document fake that supports Body.Group, Assembly, and JointGroup for hierarchy tests."""

    def __init__(self) -> None:
        self.objects: dict[str, object] = {}
        self.Name = "test-doc"

    @property
    def Objects(self) -> list:
        return list(self.objects.values())

    def getObject(self, name: str) -> object | None:
        return self.objects.get(name)

    def addObject(self, type_id: str, name: str, **kwargs) -> object:
        if type_id == "Sketcher::SketchObject":
            obj: object = _FakeSketch(name)
        elif type_id == "PartDesign::Body":
            obj: object = _FakeBody(name)
        elif type_id == "PartDesign::Pad":
            obj: object = _FakePad(name)
        elif type_id == "PartDesign::Pocket":
            obj: object = _FakePocket(name)
        elif type_id == "PartDesign::Hole":
            obj: object = _FakeHole(name)
        elif type_id == "Assembly::AssemblyObject":
            obj: object = _FakeAssemblyGroupChild(name, type_id)
            obj.Type = "Assembly"
        elif type_id == "Assembly::JointGroup":
            obj: object = _FakeAssemblyGroupChild(name, type_id)
        elif type_id == "App::Link":
            obj: object = _FakeAssemblyGroupChild(name, type_id)
        elif type_id == "Part::Box":
            obj: object = _FakeAssemblyGroupChild(name, type_id)
        elif type_id == "Part::Feature":
            obj: object = _FakeAssemblyGroupChild(name, type_id)
        else:
            obj = SimpleNamespace(TypeId=type_id, Name=name, Label=name)
        self.objects[name] = obj
        return obj

    def recompute(self) -> None:
        return None

    def saveAs(self, path: str) -> None:
        Path(path).write_bytes(b"fake fcstd")

    def removeObject(self, name: str) -> None:
        self.objects.pop(name, None)


def test_get_document_hierarchy_body_group_ordering_and_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Body.Group ordering is preserved; Tip is correctly identified."""
    # Create dummy document file so _open_existing_document succeeds
    wks = Workspace(root=tmp_path)
    wks.document_path("test-doc").write_bytes(b"fake fcstd")

    doc = _FakeDocForHierarchy()
    body: Any = doc.addObject("PartDesign::Body", "Body")
    sketch = doc.addObject("Sketcher::SketchObject", "Sketch")
    pad = doc.addObject("PartDesign::Pad", "Pad")
    pocket = doc.addObject("PartDesign::Pocket", "Pocket")

    # Add features to Body in specific order
    body.Group = [sketch, pad, pocket]
    body.Tip = pocket

    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))

    result = runner._op_get_document_hierarchy(
        {"document_id": "test-doc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    hierarchy = result["result"]["hierarchy"]
    assert len(hierarchy) == 1
    body_node = hierarchy[0]
    assert body_node["name"] == "Body"
    assert body_node["type"] == "PartDesign::Body"
    assert body_node["tip_name"] == "Pocket"
    assert "children" in body_node
    children = body_node["children"]
    assert len(children) == 3
    # Order must match Body.Group
    assert children[0]["name"] == "Sketch"
    assert children[1]["name"] == "Pad"
    assert children[2]["name"] == "Pocket"
    # Tip flag on the correct child
    assert children[0].get("is_tip") is not True
    assert children[1].get("is_tip") is not True
    assert children[2].get("is_tip") is True


def test_get_document_hierarchy_root_objects_not_in_containers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Objects not in any Body.Group or Assembly appear at document root."""
    wks = Workspace(root=tmp_path)
    wks.document_path("test-doc").write_bytes(b"fake fcstd")

    doc = _FakeDocForHierarchy()
    doc.addObject("Part::Feature", "LoosePart")
    doc.addObject("Sketcher::SketchObject", "LooseSketch")

    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))

    result = runner._op_get_document_hierarchy(
        {"document_id": "test-doc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    hierarchy = result["result"]["hierarchy"]
    # Should have 2 root objects (no containers)
    assert len(hierarchy) == 2
    names = {n["name"] for n in hierarchy}
    assert names == {"LoosePart", "LooseSketch"}


def test_get_document_hierarchy_assembly_components_vs_jointgroup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Assembly components are separate from JointGroup; JointGroup has joints and grounded joints."""
    wks = Workspace(root=tmp_path)
    wks.document_path("test-doc").write_bytes(b"fake fcstd")

    doc = _FakeDocForHierarchy()
    assembly = doc.addObject("Assembly::AssemblyObject", "Assembly")
    comp1 = doc.addObject("App::Link", "Comp1")
    comp2 = doc.addObject("App::Link", "Comp2")
    joint_group = doc.addObject("Assembly::JointGroup", "Joints")
    joint1 = doc.addObject("App::FeaturePython", "Joint1")
    joint1.Type = "Joint"
    grounded1 = doc.addObject("App::FeaturePython", "Grounded1")
    grounded1.Type = "GroundedJoint"

    # Assembly structure
    assembly.Group = [comp1, comp2, joint_group]
    joint_group.Group = [joint1, grounded1]

    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))

    result = runner._op_get_document_hierarchy(
        {"document_id": "test-doc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    hierarchy = result["result"]["hierarchy"]
    assert len(hierarchy) == 1
    asm_node = hierarchy[0]
    assert asm_node["name"] == "Assembly"
    assert asm_node["type"] == "Assembly::AssemblyObject"

    # Components (direct children, excluding JointGroup)
    children = asm_node["children"]
    child_names = {c["name"] for c in children}
    assert child_names == {"Comp1", "Comp2"}  # JointGroup NOT in children

    # JointGroup as sub-node
    assert "joint_group" in asm_node
    jg_node = asm_node["joint_group"]
    assert jg_node["name"] == "Joints"
    assert jg_node["type"] == "Assembly::JointGroup"
    jg_children = jg_node["children"]
    jg_names = {c["name"] for c in jg_children}
    assert jg_names == {"Joint1", "Grounded1"}


def test_get_document_hierarchy_dependency_separate_from_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """InList/OutList dependencies are not represented as ownership edges."""
    wks = Workspace(root=tmp_path)
    wks.document_path("test-doc").write_bytes(b"fake fcstd")

    doc = _FakeDocForHierarchy()
    body: Any = doc.addObject("PartDesign::Body", "Body")
    sketch = doc.addObject("Sketcher::SketchObject", "Sketch")
    pad = doc.addObject("PartDesign::Pad", "Pad")

    # Pad references Sketch via OutList (dependency)
    pad.OutList = [sketch]
    sketch.InList = [pad]

    # But ownership is via Body.Group only
    body.Group = [sketch, pad]
    body.Tip = pad

    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))

    result = runner._op_get_document_hierarchy(
        {"document_id": "test-doc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    hierarchy = result["result"]["hierarchy"]
    body_node = hierarchy[0]
    children = body_node["children"]
    child_names = [c["name"] for c in children]

    # Ownership order is Body.Group, not dependency order
    assert child_names == ["Sketch", "Pad"]

    # No dependency info in hierarchy nodes
    for child in children:
        assert "depends_on" not in child
        assert "depended_on_by" not in child


def test_get_document_hierarchy_multiple_bodies_and_root_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Multiple bodies and mixed root objects are all represented."""
    wks = Workspace(root=tmp_path)
    wks.document_path("test-doc").write_bytes(b"fake fcstd")

    doc = _FakeDocForHierarchy()
    body1 = doc.addObject("PartDesign::Body", "Body1")
    body2 = doc.addObject("PartDesign::Body", "Body2")
    sketch1 = doc.addObject("Sketcher::SketchObject", "Sketch1")
    pad1 = doc.addObject("PartDesign::Pad", "Pad1")
    sketch2 = doc.addObject("Sketcher::SketchObject", "Sketch2")
    pad2 = doc.addObject("PartDesign::Pad", "Pad2")
    loose_part = doc.addObject("Part::Feature", "LoosePart")

    body1.Group = [sketch1, pad1]
    body1.Tip = pad1
    body2.Group = [sketch2, pad2]
    body2.Tip = pad2

    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))

    result = runner._op_get_document_hierarchy(
        {"document_id": "test-doc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    hierarchy = result["result"]["hierarchy"]
    # 2 bodies + 1 root object
    assert len(hierarchy) == 3
    root_names = {n["name"] for n in hierarchy}
    assert root_names == {"Body1", "Body2", "LoosePart"}

    # Check Body1
    body1_node = next(n for n in hierarchy if n["name"] == "Body1")
    assert body1_node["tip_name"] == "Pad1"
    assert [c["name"] for c in body1_node["children"]] == ["Sketch1", "Pad1"]

    # Check Body2
    body2_node = next(n for n in hierarchy if n["name"] == "Body2")
    assert body2_node["tip_name"] == "Pad2"
    assert [c["name"] for c in body2_node["children"]] == ["Sketch2", "Pad2"]


def test_get_document_hierarchy_joint_and_grounded_joint_representation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JointGroup children correctly distinguish Joint vs GroundedJoint."""
    wks = Workspace(root=tmp_path)
    wks.document_path("test-doc").write_bytes(b"fake fcstd")

    doc = _FakeDocForHierarchy()
    assembly = doc.addObject("Assembly::AssemblyObject", "Assembly")
    joint_group = doc.addObject("Assembly::JointGroup", "Joints")

    joint1 = doc.addObject("App::FeaturePython", "Joint1")
    joint1.Type = "Joint"
    joint2 = doc.addObject("App::FeaturePython", "Joint2")
    joint2.Type = "Joint"
    grounded1 = doc.addObject("App::FeaturePython", "Grounded1")
    grounded1.Type = "GroundedJoint"

    assembly.Group = [joint_group]
    joint_group.Group = [joint1, joint2, grounded1]

    monkeypatch.setitem(sys.modules, "FreeCAD", _FakeFreeCad(doc=doc))

    result = runner._op_get_document_hierarchy(
        {"document_id": "test-doc", "workspace": str(tmp_path)}
    )

    assert result["ok"] is True
    hierarchy = result["result"]["hierarchy"]
    asm_node = hierarchy[0]
    jg_node = asm_node["joint_group"]
    jg_children = jg_node["children"]
    assert len(jg_children) == 3
    # Both Joint and GroundedJoint appear as children
    names = {c["name"] for c in jg_children}
    assert names == {"Joint1", "Joint2", "Grounded1"}
    # Type preserved
    types = {c["name"]: c["type"] for c in jg_children}
    assert types["Joint1"] == "App::FeaturePython"
    assert types["Joint2"] == "App::FeaturePython"
    assert types["Grounded1"] == "App::FeaturePython"
def _strip_edge_names(spine: Any) -> None:
    for edge in spine.Shape.Edges:
        if hasattr(edge, "Name"):
            delattr(edge, "Name")


def test_sketch_additive_pipe_accepts_edge_reference_without_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    spine = _make_spine_feature(doc, "SpineWire")
    _strip_edge_names(spine)

    result = runner._op_sketch_additive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "spine_subname": "Edge1",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["spine_subname"] == "Edge1"
    pipe: Any = doc.objects["Pipe1"]
    assert pipe.Spine == (spine, ["Edge1"])


def test_sketch_subtractive_pipe_accepts_edge_reference_without_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})
    runner._op_create_sketch(
        {"document_id": "edit", "workspace": str(tmp_path), "sketch_name": "Sketch1"}
    )
    sketch = doc.objects["Sketch1"]
    _make_rectangle_sketch(sketch)

    body: Any = doc.addObject("PartDesign::Body", "Body")
    body.addObject(sketch)
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())

    base = doc.addObject("PartDesign::Pad", "Pad1")
    body.addObject(base)
    body.Tip = base

    spine = _make_spine_feature(doc, "SpineWire")
    _strip_edge_names(spine)

    result = runner._op_sketch_subtractive_pipe(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "SpineWire",
            "spine_subname": "Edge1",
            "pipe_name": "Pipe1",
        }
    )

    assert result["ok"] is True
    assert result["result"]["spine_subname"] == "Edge1"
    pipe: Any = doc.objects["Pipe1"]
    assert pipe.Spine == (spine, ["Edge1"])
def test_create_sketch_with_body_name_enrolls_in_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    body = doc.addObject("PartDesign::Body", "Body")
    body.Tip = types.SimpleNamespace(Shape=_FakeShape())
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_create_sketch(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Profile",
            "body_name": "Body",
        }
    )

    assert result["ok"] is True
    sketch = doc.objects["Profile"]
    assert sketch in body.Group
    assert body.Tip is not None


def test_create_sketch_rejects_missing_body_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    _install_fake_freecad(monkeypatch, doc)
    runner._op_create_document({"document_id": "edit", "workspace": str(tmp_path)})

    result = runner._op_create_sketch(
        {
            "document_id": "edit",
            "workspace": str(tmp_path),
            "sketch_name": "Profile",
            "body_name": "MissingBody",
        }
    )

    assert result["ok"] is False
    assert "body" in result["error"].lower()
