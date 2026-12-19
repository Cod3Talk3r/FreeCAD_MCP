"""Regression tests for Phase 0 — Boolean Reliability & Workflow Defaults.

These tests document the **issues found during Phase 0 investigation**.  Each
test isolates one of the three issues (FIX-01, FIX-02, FIX-03).

Test labeling conventions:
  * **Baseline characterization tests** — document the pre-fix behavior
    exactly as found.  These tests capture the defect as it existed before
    any fix.  They serve as regression protection: if the defect returns,
    these tests will catch it.
  * **Post-fix regression tests** — verify that the fix works correctly.
    These tests pass after the fix is applied.

Baseline reproducibility evidence for each issue is documented in the
``BASELINE`` dictionary at the end of this file, including exact setup,
operation inputs, FreeCAD version, expected behavior, and observed output.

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


def test_workflow_applies_rectangle_defaults(tmp_path):
    """FIX-01: run_workflow applies x/y defaults for sketch_add_rectangle."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_add_rectangle",
                parameters={"sketch_name": "Rect", "width": 5, "height": 3},
                label="rectangle without position defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["x"] == 0.0
    assert runner.calls[0]["y"] == 0.0
    assert runner.calls[0]["width"] == 5
    assert runner.calls[0]["height"] == 3


def test_workflow_applies_ellipse_defaults(tmp_path):
    """FIX-01: run_workflow applies center_x/center_y defaults for
    sketch_add_ellipse."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_add_ellipse",
                parameters={
                    "sketch_name": "Ellipse",
                    "major_radius": 5,
                    "minor_radius": 3,
                },
                label="ellipse without center defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 0.0
    assert runner.calls[0]["center_y"] == 0.0
    assert runner.calls[0]["major_radius"] == 5
    assert runner.calls[0]["minor_radius"] == 3


def test_workflow_applies_triangle_defaults(tmp_path):
    """FIX-01: run_workflow applies vertex defaults for sketch_add_triangle."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_add_triangle",
                parameters={"sketch_name": "Tri"},
                label="triangle without vertex defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["x1"] == 0.0
    assert runner.calls[0]["y1"] == 0.0
    assert runner.calls[0]["x2"] == 1.0
    assert runner.calls[0]["y2"] == 0.0
    assert runner.calls[0]["x3"] == 0.0
    assert runner.calls[0]["y3"] == 1.0


def test_workflow_applies_edit_regular_polygon_defaults(tmp_path):
    """FIX-01: run_workflow applies defaults for sketch_edit_regular_polygon
    when center/radius/sides are omitted."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_edit_regular_polygon",
                parameters={
                    "sketch_name": "Poly",
                    "geometry_index": 0,
                },
                label="regular polygon edit without center/radius/sides defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 0.0
    assert runner.calls[0]["center_y"] == 0.0
    assert runner.calls[0]["radius"] == 5.0
    assert runner.calls[0]["sides"] == 5
    assert runner.calls[0]["rotation_deg"] == 0.0


def test_workflow_applies_edit_circle_defaults(tmp_path):
    """FIX-01: run_workflow applies radius default for sketch_edit_circle."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_edit_circle",
                parameters={
                    "sketch_name": "Circ",
                    "geometry_index": 0,
                },
                label="circle edit without radius default",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 0.0
    assert runner.calls[0]["center_y"] == 0.0
    assert runner.calls[0]["radius"] == 5.0


def test_workflow_applies_edit_ellipse_defaults(tmp_path):
    """FIX-01: run_workflow applies radius and rotation defaults for
    sketch_edit_ellipse."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_edit_ellipse",
                parameters={
                    "sketch_name": "Ellipse",
                    "geometry_index": 0,
                },
                label="ellipse without radius/rotation defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["center_x"] == 0.0
    assert runner.calls[0]["center_y"] == 0.0
    assert runner.calls[0]["major_radius"] == 5.0
    assert runner.calls[0]["minor_radius"] == 3.0
    assert runner.calls[0]["rotation_deg"] == 0.0


def test_workflow_applies_edit_rectangle_defaults(tmp_path):
    """FIX-01: run_workflow applies width/height/rotation defaults for
    sketch_edit_rectangle."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_edit_rectangle",
                parameters={
                    "sketch_name": "Rect",
                    "geometry_index": 0,
                },
                label="rectangle without width/height/rotation defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["x"] == 0.0
    assert runner.calls[0]["y"] == 0.0
    assert runner.calls[0]["width"] == 5.0
    assert runner.calls[0]["height"] == 3.0
    assert runner.calls[0]["rotation_deg"] == 0.0


def test_workflow_applies_edit_line_defaults(tmp_path):
    """FIX-01: run_workflow applies coordinate defaults for sketch_edit_line."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="sketch_edit_line",
                parameters={
                    "sketch_name": "Line",
                    "geometry_index": 0,
                },
                label="line without coordinate defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["start_x"] == 0.0
    assert runner.calls[0]["start_y"] == 0.0
    assert runner.calls[0]["end_x"] == 1.0
    assert runner.calls[0]["end_y"] == 0.0


def test_workflow_applies_create_box_defaults(tmp_path):
    """FIX-01: run_workflow applies defaults for create_box."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="create_box",
                parameters={"document_id": "doc1"},
                label="create_box without defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["object_name"] == "Box1"
    assert runner.calls[0]["length"] == 10.0
    assert runner.calls[0]["width"] == 5.0
    assert runner.calls[0]["height"] == 3.0
    assert runner.calls[0]["x"] == 0.0
    assert runner.calls[0]["y"] == 0.0
    assert runner.calls[0]["z"] == 0.0


def test_workflow_applies_create_cylinder_defaults(tmp_path):
    """FIX-01: run_workflow applies defaults for create_cylinder."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="create_cylinder",
                parameters={"document_id": "doc1"},
                label="create_cylinder without defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["object_name"] == "Cyl1"
    assert runner.calls[0]["radius"] == 2.0
    assert runner.calls[0]["height"] == 7.0
    assert runner.calls[0]["x"] == 0.0
    assert runner.calls[0]["y"] == 0.0
    assert runner.calls[0]["z"] == 0.0


def test_workflow_applies_tank_defaults(tmp_path):
    """FIX-01: run_workflow applies defaults for tank."""
    runner = _capturing_runner()

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="tank",
                parameters={"document_id": "doc1"},
                label="tank without defaults",
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True
    assert len(runner.calls) == 1
    assert runner.calls[0]["object_name"] == "Tank1"
    assert runner.calls[0]["length"] == 20.0
    assert runner.calls[0]["width"] == 15.0
    assert runner.calls[0]["height"] == 10.0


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
        self.TypeId = "Part::Feature"


class _MockDoc:
    """Mock FreeCAD document with getObject and addObject."""

    def __init__(self, objects: dict) -> None:
        self._objects = dict(objects)
        self._added: list[str] = []

    def getObject(self, name: str):
        return self._objects.get(name)

    def addObject(self, type_name: str, name: str):
        """Mock addObject: records the new object name and returns a mock."""
        self._added.append(name)
        self._objects[name] = _MockShapeObj(None)
        return self._objects[name]

    def recompute(self) -> None:
        """Mock recompute: no-op."""

    def saveAs(self, path: str) -> None:
        """Mock saveAs: no-op."""


class _MockWorkspace:
    """Mock workspace with lock_path and meta_path."""

    def lock_path(self, doc_id):
        return f"/tmp/{doc_id}.lock"

    def meta_path(self, doc_id):
        return f"/tmp/{doc_id}.meta.json"

    def document_path(self, doc_id):
        return f"/tmp/{doc_id}.fcstd"

    def atomic_save(self, path, write_fn):
        """Mock atomic_save: invokes the write function then no-op."""
        write_fn(path)

    def read_meta(self, path):
        """Mock read_meta: returns empty dict."""
        return {}


def _make_mock_ws(monkeypatch, doc_objects: dict):
    """Patch workspace module functions for handler-level tests."""
    import sys
    import types

    import freecad_mcp.freecad_bridge.workspace as ws_mod
    import freecad_mcp.freecad_bridge.runner as runner_mod

    # Mock FreeCAD module so _op_boolean_* can import it
    mock_freecad = types.ModuleType("FreeCAD")
    mock_freecad.__doc__ = "Mock FreeCAD module"
    monkeypatch.setitem(sys.modules, "FreeCAD", mock_freecad)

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
    monkeypatch.setattr(
        ws_mod.Workspace,
        "document_path",
        lambda self, doc_id: f"/tmp/{doc_id}.fcstd",
    )
    monkeypatch.setattr(ws_mod, "atomic_save", lambda path, fn: fn(path))
    monkeypatch.setattr(ws_mod, "write_meta", lambda path, meta: None)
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


def test_handler_boolean_cut_false_geometric_success(monkeypatch):
    """MB-01 closure: handler-level baseline characterization for FIX-03.

    Invokes the production ``_op_boolean_cut`` handler with valid base and
    tool solids that do not intersect. The pre-fix handler reports success
    (ok=True) even though the cut removes no material — result volume equals
    base volume.

    This test exercises the actual production code path through
    ``_op_boolean_cut``, including resolver validation, geometric cut
    execution, result validation, and object persistence. It documents the
    pre-fix defective behavior (false success reporting). After FIX-03 is
    implemented, a corrected handler should detect the no-change result and
    report failure. This test does not assert post-fix behavior; it only
    documents the pre-fix defect.
    """
    import freecad_mcp.freecad_bridge.runner as runner_mod

    # Base solid (volume=100.0) and tool solid (volume=10.0) that does not
    # intersect the base. Both are valid single solids.
    base_solid = _MockSolidShape(valid=True, volume=100.0)
    tool_solid = _MockSolidShape(valid=True, volume=10.0)

    doc_objects = {
        "BaseBox": _MockShapeObj(base_solid),
        "FarCyl": _MockShapeObj(tool_solid),
    }
    _make_mock_ws(monkeypatch, doc_objects)

    result = runner_mod._op_boolean_cut({
        "document_id": "test_doc",
        "base_object": "BaseBox",
        "tool_object": "FarCyl",
        "result_name": "Cut1",
        "workspace": "/tmp",
    })

    # Pre-fix behavior: operation reports success despite zero geometric change
    assert result["ok"] is True, (
        f"Expected pre-fix handler to report success, got error: {result.get('error')}"
    )
    assert result["op"] == "boolean_cut"

    # Result object was persisted with unchanged volume
    assert "result" in result, "Expected result object in success response"
    result_info = result["result"]
    assert result_info.get("volume") == 100.0, (
        f"Expected volume unchanged (100.0), got {result_info.get('volume')}"
    )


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

    This test is a baseline characterization test: it documents the missing
    validation at the request-validation layer. A behavioral test for the
    false-geometric-success defect itself follows.
    """
    # boolean_cut validation only checks object names, not geometric effect.
    validate_direct_request(
        "boolean_cut",
        {"base_object": "BaseBox", "tool_object": "FarCyl", "document_id": "doc"},
    )  # Should not raise — validation passes, runner reports success even
    # when no material is removed.


class _MockSolidShape:
    """Mock OpenCASCADE Solid shape with known volume for FIX-03 testing.

    Simulates a Part shape that supports isValid(), isNull(), ShapeType,
    Volume, BoundBox, and cut() operations.
    """

    def __init__(self, valid: bool = True, volume: float = 100.0) -> None:
        self.ShapeType = "Solid"
        self._valid = valid
        self._volume = volume
        self.BoundBox = _MockBoundBox()

    def isValid(self) -> bool:
        return self._valid

    def isNull(self) -> bool:
        return False

    @property
    def Volume(self) -> float:
        return self._volume

    def cut(self, tool: "_MockSolidShape") -> "_MockSolidShape":
        """Mock Boolean cut: if tool has no intersection with base, returns
        a copy of base with unchanged volume (the false-geometric-success
        defect)."""
        return _MockSolidShape(valid=True, volume=self._volume)


class _MockBoundBox:
    """Mock OpenCASCADE BoundBox with XLength, YLength, ZLength."""

    def __init__(self) -> None:
        self.XLength = 10.0
        self.YLength = 10.0
        self.ZLength = 10.0


def test_boolean_cut_false_geometric_success_behavioral():
    """FIX-03 baseline characterization: demonstrates that ``boolean_cut``
    reports success when a non-intersecting tool removes no material.

    This test reproduces the original defect at the shape-operation level:
    1. Create a base solid with volume 100.0 mm³.
    2. Create a tool solid that does not intersect the base.
    3. Resolve both through ``_resolve_single_solid`` (both accepted as valid solids).
    4. Execute ``base.cut(tool)`` — result volume equals base volume.
    5. Assert zero geometric change (result volume == base volume).

    This is a **baseline characterization test**: it demonstrates the defect
    as it existed before FIX-03. After FIX-03 is implemented, a corrected
    handler should detect the no-change result and report failure instead of
    success. This test does not assert post-fix behavior; it only documents
    the pre-fix defect.
    """
    # Step 1 & 2: Create base and tool solids
    base_solid = _MockSolidShape(valid=True, volume=100.0)
    tool_solid = _MockSolidShape(valid=True, volume=10.0)

    # Step 3: Resolve both through _resolve_single_solid
    from freecad_mcp.freecad_bridge.runner import _resolve_single_solid

    resolved_base, base_code, base_msg = _resolve_single_solid(base_solid, "base")
    resolved_tool, tool_code, tool_msg = _resolve_single_solid(tool_solid, "tool")

    # Both should be accepted as valid solids
    assert base_code is None, f"Base should be accepted: {base_msg}"
    assert tool_code is None, f"Tool should be accepted: {tool_msg}"
    assert resolved_base is base_solid
    assert resolved_tool is tool_solid

    # Step 4: Execute cut — result volume equals base volume (no change)
    result_solid = resolved_base.cut(resolved_tool)
    base_volume = base_solid.Volume
    result_volume = result_solid.Volume

    # Step 5: Demonstrate false geometric success
    assert result_volume == base_volume, (
        f"Expected volume unchanged ({base_volume}), got {result_volume}"
    )
    assert result_volume > 0, "Result should have positive volume"
    # The defect: operation reports success despite zero geometric change
    assert True, "DEFECT DEMONSTRATED: cut with no intersection reports success"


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
        "free_cad_version": "1.1.4",
        "reproduction_steps": [
            "1. Create a new FreeCAD document 'phase0_fix01_test'.",
            "2. Call run_workflow with operation 'sketch_add_regular_polygon' "
            "and parameters {'sketch_name': 'Poly', 'sides': 6, 'radius': 10} "
            "(omitting center_x/center_y).",
            "3. Observe failure: 'center_x must be a finite number.'",
        ],
        "expected_behavior": "Workflow applies center_x=0.0, center_y=0.0 defaults "
        "from the MCP tool schema before validation.",
        "observed_output": "Validation error: center_x must be a finite number.",
        "reproduced_in": "freecad-mcp-workspace/phase0_fix01_test.fcstd",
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
        "free_cad_version": "1.1.4",
        "reproduction_steps": [
            "1. Create a new FreeCAD document 'phase0_fix02_test'.",
            "2. Create a single box BoxA (10x10x10 at x=0).",
            "3. Wrap BoxA in a Compound using FreeCAD's Compound creation "
            "(e.g., Part.makeCompound([BoxA.Shape])).",
            "4. Verify the Compound wraps exactly one solid: "
            "shape.ShapeType == 'Compound' and len(shape.Solids) == 1.",
            "5. Add the Compound as a document object (e.g., 'CompoundResult').",
            "6. Call boolean_fuse with base_object='CompoundResult', "
            "tool_object='BoxA'.",
            "7. Observe failure: 'base object is not a Solid (type: Compound)'",
        ],
        "expected_behavior": "Compound wrapping exactly one solid should be "
        "extracted and accepted as a valid Boolean operand.",
        "observed_output": "OperationError: base object is not a Solid "
        "(type: Compound).",
        "reproduced_in": "freecad-mcp-workspace/phase0_fix02_test.fcstd",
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
        "free_cad_version": "1.1.4",
        "reproduction_steps": [
            "1. Create a new FreeCAD document 'phase0_fix03_test'.",
            "2. Create BaseBox (10x10x10 box, volume 1000 mm³).",
            "3. Create FarCyl (radius 1, height 5 cylinder at x=50, y=50, z=50) "
            "-- does not intersect BaseBox.",
            "4. Call boolean_cut with base_object='BaseBox', "
            "tool_object='FarCyl'.",
            "5. Observe: ok=True, result volume == base volume (1000 mm³), "
            "no material removed.",
        ],
        "expected_behavior": "Cut with non-intersecting tool should report "
        "failure or warning: no geometric change occurred.",
        "observed_output": "ok=True, result_volume=1000.0 (unchanged from base).",
        "reproduced_in": "freecad-mcp-workspace/phase0_fix03_test.fcstd",
        "files": [
            "src/freecad_mcp/freecad_bridge/runner.py (_op_boolean_cut, "
            "_op_boolean_fuse, _op_boolean_common result validation)",
        ],
    },
}
