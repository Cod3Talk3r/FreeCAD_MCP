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
from freecad_mcp.freecad_bridge.runner import handle_request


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


# ---------------------------------------------------------------------------
# FIX-02 — Compound input rejected by Boolean handlers
# ---------------------------------------------------------------------------


def test_direct_validation_does_not_resolve_compound_for_boolean():
    """FIX-02: ``validate_direct_request`` for ``boolean_fuse`` does not apply
    any Compound-to-Solid resolution — that happens only in the runner, and
    only for RESULT objects, not INPUT objects.

    This unit test confirms the validation layer has no Compound handling.
    The runner-level rejection (runner.py:2814-2815) requires FreeCAD shapes
    and is exercised in real-CAD integration tests.
    """
    # boolean_fuse validation only checks object name presence, not shape type.
    # No Compound resolution happens here — confirming the gap.
    validate_direct_request(
        "boolean_fuse",
        {"base_object": "CompoundObj", "tool_object": "SolidTool", "document_id": "doc"},
    )  # Should not raise — validation passes, runner rejects Compound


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
