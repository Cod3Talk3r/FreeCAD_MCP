"""Regression tests for Phase 0 — Boolean Reliability & Workflow Defaults.

These tests document the **current broken behaviour** before the Phase 1–3 fixes
are applied.  Each test isolates one of the three issues (FIX-01, FIX-02,
FIX-03) and should FAIL with the current code, PASS after the fix.

Issues documented here:
  FIX-01  Workflow path does not apply operation-specific parameter defaults
          (e.g. ``center_x``/``center_y`` for ``sketch_add_regular_polygon``)
          before passing params to ``validate_direct_request``.
  FIX-02  Boolean input validation rejects ``Compound`` shapes even when they
          contain exactly one solid; only the result path extracts from
          Compound.
  FIX-03  Boolean operations report success when no meaningful geometric
          change occurs (e.g. cutting with a non-intersecting tool).
"""

from __future__ import annotations

from typing import Any

import pytest

from freecad_mcp.app.contracts import BuildRequest
from freecad_mcp.app.direct import DirectBackend, validate_direct_request
from freecad_mcp.app.workflows import execute_workflow
from freecad_mcp.app.workflow_contracts import WorkflowStepRequest
from freecad_mcp.freecad_bridge.runner import _resolve_single_solid, handle_request


# ---------------------------------------------------------------------------
# FIX-01 — Workflow parameter defaults not applied
# ---------------------------------------------------------------------------


def _capturing_runner() -> Any:
    """Fake op_runner that records params and returns a trivial success."""
    calls: list[dict[str, Any]] = []

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append(dict(params))
        return {"ok": True, "op": op, "result": {"name": "Poly"}}

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


def test_workflow_sketch_add_regular_polygon_applies_center_defaults(tmp_path):
    """FIX-01: run_workflow applies center_x/center_y defaults before
    forwarding params to the runner, matching direct tool behavior."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_add_regular_polygon",
                parameters={"sketch_name": "Poly", "sides": 6, "radius": 10},
                label="polygon without center defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    # Workflow completes and defaults are now applied.
    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 0.0, (
        "execute_workflow did not apply center_x=0.0 default before forwarding"
    )
    assert runner.calls[0]["center_y"] == 0.0, (
        "execute_workflow did not apply center_y=0.0 default before forwarding"
    )
    assert runner.calls[0]["rotation_deg"] == 0.0, (
        "execute_workflow did not apply rotation_deg=0 default before forwarding"
    )
    assert runner.calls[0]["sides"] == 6
    assert runner.calls[0]["radius"] == 10

    # Separately confirm that direct validation DOES reject missing center_x.
    with pytest.raises(ValueError, match="center_x must be a finite number"):
        validate_direct_request(
            "sketch_add_regular_polygon",
            {"sketch_name": "Poly", "sides": 6, "radius": 10},
        )


def test_workflow_applies_circle_center_defaults(tmp_path):
    """FIX-01: run_workflow applies center_x/center_y defaults for
    sketch_add_circle as well."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_add_circle",
                parameters={"sketch_name": "Circ", "radius": 5},
                label="circle without center defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 0.0
    assert runner.calls[0]["center_y"] == 0.0
    assert runner.calls[0]["radius"] == 5


def test_workflow_preserves_explicit_center_values(tmp_path):
    """FIX-01: Explicitly provided center values are not overwritten by
    defaults."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_add_regular_polygon",
                parameters={
                    "sketch_name": "Poly",
                    "sides": 6,
                    "radius": 10,
                    "center_x": 3.5,
                    "center_y": -2.0,
                },
                label="polygon with explicit center",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 3.5
    assert runner.calls[0]["center_y"] == -2.0
    assert runner.calls[0]["rotation_deg"] == 0.0  # default still applied


def test_direct_validation_requires_center_x_y():
    """FIX-01: ``validate_direct_request`` requires center_x/center_y with
    no defaults, unlike the MCP tool schema which defaults them to 0.0."""
    with pytest.raises(ValueError, match="center_x must be a finite number"):
        validate_direct_request(
            "sketch_add_regular_polygon",
            {"sketch_name": "Poly", "sides": 6, "radius": 10},
        )


def test_direct_validation_accepts_center_x_y_explicit():
    """FIX-01: Providing center_x/center_y explicitly passes validation."""
    # Should not raise
    validate_direct_request(
        "sketch_add_regular_polygon",
        {"sketch_name": "Poly", "center_x": 0.0, "center_y": 0.0, "sides": 6, "radius": 10},
    )


# ---------------------------------------------------------------------------
# FIX-02 — Compound input rejected by Boolean handlers
# ---------------------------------------------------------------------------


class _MockSolid:
    """Mock OpenCASCADE Solid shape."""

    def __init__(self, valid: bool = True, volume: float = 100.0) -> None:
        self.ShapeType = "Solid"
        self._valid = valid
        self.Volume = volume

    def isValid(self) -> bool:
        return self._valid

    def isNull(self) -> bool:
        return False


class _MockCompound:
    """Mock OpenCASCADE Compound shape.

    Uses ``child_shapes`` (mapped to FreeCAD's ``childShapes()``) to enumerate
    direct children, which is what ``_resolve_single_solid`` now inspects
    instead of the aggregate ``Solids``/``Wires`` properties.
    """

    def __init__(
        self,
        child_shapes: list | None = None,
        valid: bool = True,
    ) -> None:
        self.ShapeType = "Compound"
        self._children = child_shapes if child_shapes is not None else []
        self._valid = valid

    def isValid(self) -> bool:
        return self._valid

    def isNull(self) -> bool:
        return False

    def childShapes(self) -> list:
        return list(self._children)


class _MockNullShape:
    """Mock native FreeCAD null Part.Shape (not Python None)."""

    def __init__(self) -> None:
        self.ShapeType = "Compound"

    def isNull(self) -> bool:
        return True

    def isValid(self) -> bool:
        return True

    def childShapes(self) -> list:
        return []


class _MockInvalidWrapper:
    """Mock invalid Compound wrapper (isValid() returns False)."""

    def __init__(self) -> None:
        self.ShapeType = "Compound"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return False

    def childShapes(self) -> list:
        return []


class _MockShell:
    """Mock OpenCASCADE Shell shape (not a Solid)."""

    def __init__(self) -> None:
        self.ShapeType = "Shell"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True


class _MockFace:
    """Mock OpenCASCADE Face shape (independent geometry)."""

    def __init__(self) -> None:
        self.ShapeType = "Face"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True


class _MockEdge:
    """Mock OpenCASCADE Edge shape (independent geometry)."""

    def __init__(self) -> None:
        self.ShapeType = "Edge"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True


class _MockVertex:
    """Mock OpenCASCADE Vertex shape (independent geometry)."""

    def __init__(self) -> None:
        self.ShapeType = "Vertex"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True


# ---------------------------------------------------------------------------
# FIX-02 — resolve_single_solid acceptance
# ---------------------------------------------------------------------------


def test_resolve_single_solid_accepts_bare_solid():
    """A bare Solid with valid geometry is accepted directly."""
    solid = _MockSolid(valid=True, volume=50.0)
    resolved, error_code, error_msg = _resolve_single_solid(solid, "base")
    assert error_code is None
    assert error_msg is None
    assert resolved is solid


def test_resolve_single_solid_rejects_invalid_solid():
    """An invalid Solid is rejected with INVALID_SHAPE."""
    solid = _MockSolid(valid=False, volume=50.0)
    resolved, error_code, error_msg = _resolve_single_solid(solid, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None
    assert "not valid" in error_msg


def test_resolve_single_solid_rejects_zero_volume_solid():
    """A Solid with zero volume is rejected with NO_SOLID_FOUND."""
    solid = _MockSolid(valid=True, volume=0.0)
    resolved, error_code, error_msg = _resolve_single_solid(solid, "base")
    assert resolved is None
    assert error_code == "NO_SOLID_FOUND"
    assert error_msg is not None
    assert "empty" in error_msg


def test_resolve_single_solid_rejects_non_finite_volume():
    """A Solid with infinite volume is rejected with NO_SOLID_FOUND (mB-02)."""
    solid = _MockSolid(valid=True, volume=float("inf"))
    resolved, error_code, error_msg = _resolve_single_solid(solid, "base")
    assert resolved is None
    assert error_code == "NO_SOLID_FOUND"
    assert error_msg is not None


def test_resolve_single_solid_accepts_compound_with_one_solid():
    """A Compound wrapping exactly one solid and no other geometry is accepted."""
    solid = _MockSolid(valid=True, volume=50.0)
    compound = _MockCompound(child_shapes=[solid])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert error_code is None
    assert error_msg is None
    assert resolved is solid


def test_resolve_single_solid_rejects_compound_with_multiple_solids():
    """A Compound with multiple solids is rejected with MULTIPLE_SOLIDS."""
    solid1 = _MockSolid(valid=True, volume=50.0)
    solid2 = _MockSolid(valid=True, volume=30.0)
    compound = _MockCompound(child_shapes=[solid1, solid2])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MULTIPLE_SOLIDS"
    assert error_msg is not None
    assert "multiple solids" in error_msg or "2 solids" in error_msg


def test_resolve_single_solid_rejects_empty_compound():
    """An empty Compound (no children at all) is rejected with NO_SOLID_FOUND."""
    compound = _MockCompound(child_shapes=[])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "NO_SOLID_FOUND"
    assert error_msg is not None
    assert "empty compound" in error_msg


def test_resolve_single_solid_rejects_compound_with_no_solids_but_other_geometry():
    """A Compound with geometry but no solids is rejected with NO_SOLID_FOUND (mB-01)."""
    face = _MockFace()
    compound = _MockCompound(child_shapes=[face])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "NO_SOLID_FOUND"
    assert error_msg is not None
    assert "no solids" in error_msg


def test_resolve_single_solid_rejects_compound_with_wire():
    """A Compound with a solid and an independent wire is rejected with MIXED_TOPOLOGY."""
    solid = _MockSolid(valid=True, volume=50.0)
    wire = object()  # placeholder — will be typed as non-Solid/non-Compound
    # Simulate an independent wire child
    wire_mock = type("Wire", (), {"ShapeType": "Wire", "isNull": lambda self: False, "isValid": lambda self: True})()
    compound = _MockCompound(child_shapes=[solid, wire_mock])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None
    assert "mixed topology" in error_msg or "independent geometry" in error_msg


def test_resolve_single_solid_rejects_compound_with_face():
    """A Compound with a solid and an independent Face is rejected (MB-02)."""
    solid = _MockSolid(valid=True, volume=50.0)
    face = _MockFace()
    compound = _MockCompound(child_shapes=[solid, face])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None


def test_resolve_single_solid_rejects_compound_with_edge():
    """A Compound with a solid and an independent Edge is rejected (MB-02)."""
    solid = _MockSolid(valid=True, volume=50.0)
    edge = _MockEdge()
    compound = _MockCompound(child_shapes=[solid, edge])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None


def test_resolve_single_solid_rejects_compound_with_shell():
    """A Compound with a solid and an independent Shell is rejected (MB-02)."""
    solid = _MockSolid(valid=True, volume=50.0)
    shell = _MockShell()
    compound = _MockCompound(child_shapes=[solid, shell])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None


def test_resolve_single_solid_rejects_compound_with_vertex():
    """A Compound with a solid and an independent Vertex is rejected (MB-02)."""
    solid = _MockSolid(valid=True, volume=50.0)
    vertex = _MockVertex()
    compound = _MockCompound(child_shapes=[solid, vertex])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None


def test_resolve_single_solid_rejects_null_shape_python_none():
    """Python None is rejected with NULL_SHAPE."""
    resolved, error_code, error_msg = _resolve_single_solid(None, "base")
    assert resolved is None
    assert error_code == "NULL_SHAPE"
    assert error_msg is not None
    assert "no Part shape" in error_msg


def test_resolve_single_solid_rejects_native_null_shape():
    """A native FreeCAD null Part.Shape is rejected with NULL_SHAPE (MB-04)."""
    null_shape = _MockNullShape()
    resolved, error_code, error_msg = _resolve_single_solid(null_shape, "base")
    assert resolved is None
    assert error_code == "NULL_SHAPE"
    assert error_msg is not None


def test_resolve_single_solid_rejects_invalid_compound_wrapper():
    """An invalid Compound wrapper is rejected with INVALID_SHAPE (MB-04)."""
    wrapper = _MockInvalidWrapper()
    resolved, error_code, error_msg = _resolve_single_solid(wrapper, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None


def test_resolve_single_solid_accepts_nested_compound():
    """A nested Compound wrapping exactly one solid is accepted."""
    solid = _MockSolid(valid=True, volume=50.0)
    inner = _MockCompound(child_shapes=[solid])
    outer = _MockCompound(child_shapes=[inner])
    resolved, error_code, error_msg = _resolve_single_solid(outer, "base")
    assert error_code is None
    assert error_msg is None
    assert resolved is solid


def test_resolve_single_solid_rejects_nested_compound_with_extra_geometry():
    """A nested Compound where the inner Compound has extra geometry is rejected."""
    solid = _MockSolid(valid=True, volume=50.0)
    face = _MockFace()
    inner = _MockCompound(child_shapes=[solid, face])
    outer = _MockCompound(child_shapes=[inner])
    resolved, error_code, error_msg = _resolve_single_solid(outer, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None


def test_resolve_single_solid_rejects_invalid_compound_solid():
    """A Compound whose single solid is invalid is rejected with INVALID_SHAPE."""
    bad_solid = _MockSolid(valid=False, volume=50.0)
    compound = _MockCompound(child_shapes=[bad_solid])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None
    assert "not valid" in error_msg


def test_resolve_single_solid_rejects_shell():
    """A Shell (not a Solid) is rejected with UNSUPPORTED_SHAPE_TYPE."""
    shell = _MockShell()
    resolved, error_code, error_msg = _resolve_single_solid(shell, "base")
    assert resolved is None
    assert error_code == "UNSUPPORTED_SHAPE_TYPE"
    assert error_msg is not None
    assert "not a Solid" in error_msg


# ---------------------------------------------------------------------------
# FIX-02 — Regression coverage for latest fixes
# ---------------------------------------------------------------------------


class _MockNoChildShapes:
    """Mock shape without childShapes attribute."""

    def __init__(self) -> None:
        self.ShapeType = "Compound"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True


class _MockNonCallableChildShapes:
    """Mock shape with non-callable childShapes attribute."""

    def __init__(self) -> None:
        self.ShapeType = "Compound"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True

    childShapes = "not callable"


class _MockRaisingChildShapes:
    """Mock shape whose childShapes() raises an exception."""

    def __init__(self) -> None:
        self.ShapeType = "Compound"

    def isNull(self) -> bool:
        return False

    def isValid(self) -> bool:
        return True

    def childShapes(self) -> list:
        raise RuntimeError("inspection failed")


def test_resolve_single_solid_rejects_no_child_shapes():
    """MB-06: Shape without childShapes is rejected with INVALID_SHAPE."""
    shape = _MockNoChildShapes()
    resolved, error_code, error_msg = _resolve_single_solid(shape, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None


def test_resolve_single_solid_rejects_non_callable_child_shapes():
    """MB-06: Shape with non-callable childShapes is rejected with INVALID_SHAPE."""
    shape = _MockNonCallableChildShapes()
    resolved, error_code, error_msg = _resolve_single_solid(shape, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None


def test_resolve_single_solid_rejects_raising_child_shapes():
    """MB-06: Shape whose childShapes() raises is rejected with INVALID_SHAPE."""
    shape = _MockRaisingChildShapes()
    resolved, error_code, error_msg = _resolve_single_solid(shape, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None


def test_resolve_single_solid_nested_child_shapes_failure():
    """MB-06: Nested Compound whose childShapes() fails propagates error."""
    solid = _MockSolid(valid=True, volume=50.0)
    bad_inner = _MockRaisingChildShapes()
    outer = _MockCompound(child_shapes=[solid, bad_inner])
    resolved, error_code, error_msg = _resolve_single_solid(outer, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None


def test_resolve_single_solid_mixed_topology_reports_geometry_types():
    """mB-03: Mixed-topology diagnostic includes actual geometry types."""
    solid = _MockSolid(valid=True, volume=50.0)
    face = _MockFace()
    edge = _MockEdge()
    compound = _MockCompound(child_shapes=[solid, face, edge])
    resolved, error_code, error_msg = _resolve_single_solid(compound, "base")
    assert resolved is None
    assert error_code == "MIXED_TOPOLOGY"
    assert error_msg is not None
    assert "Face" in error_msg
    assert "Edge" in error_msg


def test_null_shape_precheck_returns_null_shape_code():
    """mB-04: Missing-shape prechecks return NULL_SHAPE error code."""
    resolved, error_code, error_msg = _resolve_single_solid(None, "base")
    assert resolved is None
    assert error_code == "NULL_SHAPE"
    assert error_msg is not None


def test_native_null_shape_returns_null_shape_code():
    """mB-04: Native null Part.Shape returns NULL_SHAPE error code."""
    null_shape = _MockNullShape()
    resolved, error_code, error_msg = _resolve_single_solid(null_shape, "base")
    assert resolved is None
    assert error_code == "NULL_SHAPE"
    assert error_msg is not None


def test_invalid_compound_wrapper_returns_invalid_shape_code():
    """mB-04: Invalid Compound wrapper returns INVALID_SHAPE error code."""
    wrapper = _MockInvalidWrapper()
    resolved, error_code, error_msg = _resolve_single_solid(wrapper, "base")
    assert resolved is None
    assert error_code == "INVALID_SHAPE"
    assert error_msg is not None


# ---------------------------------------------------------------------------
# FIX-02 — Handler-level regression tests for error code propagation (mB-05)
# ---------------------------------------------------------------------------


class _MockShapeObj:
    """Mock FreeCAD object with a Shape attribute."""

    def __init__(self, shape) -> None:
        self.Shape = shape


class _MockDoc:
    """Mock FreeCAD document with getObject."""

    def __init__(self, objects: dict) -> None:
        self._objects = objects

    def getObject(self, name: str):
        return self._objects.get(name)


class _MockWorkspace:
    """Mock workspace with lock_path and meta_path."""

    def lock_path(self, doc_id):
        return f"/tmp/{doc_id}.lock"

    def meta_path(self, doc_id):
        return f"/tmp/{doc_id}.meta.json"


def _make_mock_ws(monkeypatch, doc_objects: dict):
    """Patch workspace module functions for handler-level tests."""
    import sys
    import types

    import freecad_mcp.freecad_bridge.workspace as ws_mod
    import freecad_mcp.freecad_bridge.runner as runner_mod

    # Mock FreeCAD module so _op_boolean_* can import it
    mock_freecad = types.ModuleType("FreeCAD")
    mock_freecad.__doc__ = "Mock FreeCAD module"
    sys.modules["FreeCAD"] = mock_freecad

    monkeypatch.setattr(ws_mod, "validate_document_id", lambda x: x)
    monkeypatch.setattr(ws_mod.Workspace, "from_env", classmethod(lambda cls: _MockWorkspace()))
    monkeypatch.setattr(ws_mod.Workspace, "__init__", lambda self, root=None: None)
    monkeypatch.setattr(
        ws_mod.Workspace,
        "lock_path",
        lambda self, doc_id: f"/tmp/{doc_id}.lock",
    )
    monkeypatch.setattr(
        ws_mod.Workspace,
        "meta_path",
        lambda self, doc_id: f"/tmp/{doc_id}.meta.json",
    )
    monkeypatch.setattr(ws_mod, "try_acquire_lock", lambda *a, **k: {"status": "acquired"})
    monkeypatch.setattr(ws_mod, "read_meta", lambda *a, **k: {})
    monkeypatch.setattr(ws_mod, "release_lock", lambda *a, **k: None)
    monkeypatch.setattr(
        runner_mod,
        "_open_existing_document",
        lambda *a, **k: _MockDoc(doc_objects),
    )


def test_handler_boolean_cut_propagates_null_shape(monkeypatch):
    """mB-05: boolean_cut propagates NULL_SHAPE when base has no Part shape."""
    import freecad_mcp.freecad_bridge.runner as runner_mod

    solid = _MockSolid(valid=True, volume=50.0)
    doc_objects = {
        "BaseNoShape": _MockShapeObj(None),
        "ToolSolid": _MockShapeObj(solid),
    }
    _make_mock_ws(monkeypatch, doc_objects)

    result = runner_mod._op_boolean_cut({
        "document_id": "test_doc",
        "base_object": "BaseNoShape",
        "tool_object": "ToolSolid",
        "result_name": "Cut1",
        "workspace": "/tmp",
    })

    assert result["ok"] is False
    assert result["op"] == "boolean_cut"
    assert result["error"]["error_code"] == "NULL_SHAPE"
    assert result["error"]["message"]


def test_handler_boolean_fuse_propagates_null_shape(monkeypatch):
    """mB-05: boolean_fuse propagates NULL_SHAPE when tool has no Part shape."""
    import freecad_mcp.freecad_bridge.runner as runner_mod

    solid = _MockSolid(valid=True, volume=50.0)
    doc_objects = {
        "BaseSolid": _MockShapeObj(solid),
        "ToolNoShape": _MockShapeObj(None),
    }
    _make_mock_ws(monkeypatch, doc_objects)

    result = runner_mod._op_boolean_fuse({
        "document_id": "test_doc",
        "base_object": "BaseSolid",
        "tool_object": "ToolNoShape",
        "result_name": "Fuse1",
        "workspace": "/tmp",
    })

    assert result["ok"] is False
    assert result["op"] == "boolean_fuse"
    assert result["error"]["error_code"] == "NULL_SHAPE"
    assert result["error"]["message"]


def test_handler_boolean_common_propagates_null_shape(monkeypatch):
    """mB-05: boolean_common propagates NULL_SHAPE when base has no Part shape."""
    import freecad_mcp.freecad_bridge.runner as runner_mod

    solid = _MockSolid(valid=True, volume=50.0)
    doc_objects = {
        "BaseNoShape": _MockShapeObj(None),
        "ToolSolid": _MockShapeObj(solid),
    }
    _make_mock_ws(monkeypatch, doc_objects)

    result = runner_mod._op_boolean_common({
        "document_id": "test_doc",
        "base_object": "BaseNoShape",
        "tool_object": "ToolSolid",
        "result_name": "Common1",
        "workspace": "/tmp",
    })

    assert result["ok"] is False
    assert result["op"] == "boolean_common"
    assert result["error"]["error_code"] == "NULL_SHAPE"
    assert result["error"]["message"]


def test_handler_boolean_cut_propagates_multiple_solids(monkeypatch):
    """mB-05: boolean_cut propagates MULTIPLE_SOLIDS for multi-solid Compound base."""
    import freecad_mcp.freecad_bridge.runner as runner_mod

    solid1 = _MockSolid(valid=True, volume=50.0)
    solid2 = _MockSolid(valid=True, volume=30.0)
    multi_compound = _MockCompound(child_shapes=[solid1, solid2])
    doc_objects = {
        "BaseMulti": _MockShapeObj(multi_compound),
        "ToolSolid": _MockShapeObj(solid1),
    }
    _make_mock_ws(monkeypatch, doc_objects)

    result = runner_mod._op_boolean_cut({
        "document_id": "test_doc",
        "base_object": "BaseMulti",
        "tool_object": "ToolSolid",
        "result_name": "Cut1",
        "workspace": "/tmp",
    })

    assert result["ok"] is False
    assert result["op"] == "boolean_cut"
    assert result["error"]["error_code"] == "MULTIPLE_SOLIDS"
    assert result["error"]["message"]


def test_handler_boolean_cut_propagates_mixed_topology(monkeypatch):
    """mB-05: boolean_cut propagates MIXED_TOPOLOGY for Compound base with independent geometry."""
    import freecad_mcp.freecad_bridge.runner as runner_mod

    solid = _MockSolid(valid=True, volume=50.0)
    face = _MockFace()
    mixed_compound = _MockCompound(child_shapes=[solid, face])
    doc_objects = {
        "BaseMixed": _MockShapeObj(mixed_compound),
        "ToolSolid": _MockShapeObj(solid),
    }
    _make_mock_ws(monkeypatch, doc_objects)

    result = runner_mod._op_boolean_cut({
        "document_id": "test_doc",
        "base_object": "BaseMixed",
        "tool_object": "ToolSolid",
        "result_name": "Cut1",
        "workspace": "/tmp",
    })

    assert result["ok"] is False
    assert result["op"] == "boolean_cut"
    assert result["error"]["error_code"] == "MIXED_TOPOLOGY"
    assert result["error"]["message"]
    assert "Face" in result["error"]["message"]


def test_handler_boolean_cut_missing_object(monkeypatch):
    """mB-05: boolean_cut returns error when base object not found."""
    import freecad_mcp.freecad_bridge.runner as runner_mod

    _make_mock_ws(monkeypatch, {})

    result = runner_mod._op_boolean_cut({
        "document_id": "test_doc",
        "base_object": "NonExistent",
        "tool_object": "ToolSolid",
        "result_name": "Cut1",
        "workspace": "/tmp",
    })

    assert result["ok"] is False
    assert result["op"] == "boolean_cut"
    assert "not found" in result["error"]["message"]


def test_direct_validation_does_not_resolve_compound_for_boolean():
    """FIX-02: ``validate_direct_request`` for ``boolean_fuse`` does not apply
    any Compound-to-Solid resolution — that happens only in the runner, and
    only for RESULT objects, not INPUT objects.

    This unit test confirms the validation layer has no Compound handling.
    The runner now applies Compound resolution via ``_resolve_single_solid``
    in all three Boolean operations (_op_boolean_cut, _op_boolean_fuse,
    _op_boolean_common).
    """
    # boolean_fuse validation only checks object name presence, not shape type.
    # No Compound resolution happens here — confirming the gap.
    validate_direct_request(
        "boolean_fuse",
        {"base_object": "CompoundObj", "tool_object": "SolidTool", "document_id": "doc"},
    )  # Should not raise — validation passes, runner resolves Compound


# ---------------------------------------------------------------------------
# FIX-03 — False geometric success (Boolean with no volume change)
# ---------------------------------------------------------------------------


def test_direct_validation_does_not_check_volume_change():
    """FIX-03: ``validate_direct_request`` for ``boolean_cut`` does not check
    whether the tool actually intersects the base or removes material.

    The runner only checks ``result_volume <= 0`` (runner.py:2687-2688)
    without comparing result volume to base volume — a cut that removes
    nothing still reports ok=True.
    """
    # boolean_cut validation only checks object names, not geometric effect.
    validate_direct_request(
        "boolean_cut",
        {"base_object": "BaseBox", "tool_object": "FarCyl", "document_id": "doc"},
    )  # Should not raise — validation passes, runner reports success even
    # when no material is removed.


# ---------------------------------------------------------------------------
# Backend-level: DirectBackend.execute wraps validation errors
# ---------------------------------------------------------------------------


def test_direct_backend_raises_on_validation_error():
    """FIX-01: ``DirectBackend.execute`` propagates validation errors as
    FreeCadOperationError, which the workflow path treats as a step failure."""
    backend = DirectBackend(executor=None)  # executor unused for validation

    with pytest.raises(Exception) as exc_info:
        backend.execute(
            BuildRequest(
                operation="sketch_add_regular_polygon",
                parameters={"sketch_name": "Poly", "sides": 6, "radius": 10},
                document_id="doc1",
            )
        )

    assert "center_x" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Baseline snapshot of the three issues
# ---------------------------------------------------------------------------


BASELINE = {
    "FIX-01": {
        "issue": "Workflow path does not apply operation-specific parameter defaults",
        "symptom": "'center_x must be a finite number.' when running "
        "sketch_add_regular_polygon via run_workflow without center_x/center_y",
        "root_cause": "execute_workflow() only setdefaults document_id/workspace; "
        "does not apply center_x=0.0, center_y=0.0, rotation_deg=0",
        "files": [
            "src/freecad_mcp/app/workflows.py (execute_workflow, lines 338-363)",
            "src/freecad_mcp/app/direct.py (validate_direct_request, lines 267-291)",
        ],
    },
    "FIX-02": {
        "issue": "Boolean input validation rejects Compound shapes",
        "symptom": "'base object is not a Solid (type: Compound)'",
        "root_cause": "runner.py:2650, 2814, 2974 check shape_type != 'Solid' "
        "for INPUT objects without extracting from Compound",
        "files": [
            "src/freecad_mcp/freecad_bridge/runner.py (_op_boolean_cut, "
            "_op_boolean_fuse, _op_boolean_common input validation)",
        ],
    },
    "FIX-03": {
        "issue": "Boolean operations report success with no geometric change",
        "symptom": "Cut with non-intersecting tool returns ok=True, volume unchanged",
        "root_cause": "runner.py:2687-2688 checks result_volume <= 0 but does not "
        "compare result volume to base volume",
        "files": [
            "src/freecad_mcp/freecad_bridge/runner.py (_op_boolean_cut, "
            "_op_boolean_fuse, _op_boolean_common result validation)",
        ],
    },
}
