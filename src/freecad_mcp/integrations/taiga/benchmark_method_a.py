"""M20 Phase 4C Method A benchmark harness.

This module provides a deterministic benchmark harness for Method A workflows
(executed via ``run_workflow`` / ``execute_workflow``) that reuses existing
bridge operations, workspace isolation, artifact validation, and geometry
collection primitives.  It is intentionally isolated from Method B execution
and does not create a second CAD executor or duplicate geometry-validation
logic.

All five scenarios (B1-B5) use genuine production allowlisted operations and
exact parameters derived from real FreeCAD 1.1.4 integration tests where
available.
"""

from __future__ import annotations

import math
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from freecad_mcp.app.cad_state import CadStateCollector
from freecad_mcp.freecad_bridge import FreeCadBridge
from freecad_mcp.freecad_bridge import workspace as ws_mod
from freecad_mcp.integrations.taiga.benchmark import (
    BenchmarkClassification,
    BenchmarkResult,
    BenchmarkSaveReopen,
    BenchmarkValidation,
    classify_result,
    resolve_artifact_path,
    validate_geometry,
)
from freecad_mcp.integrations.taiga.benchmark import (
    CLASS_GEOMETRY_SUCCESS,
    CLASS_GEOMETRY_QUALITY_FAILURE,
    CLASS_MODEL_FAILURE,
    CLASS_RUNTIME_FAILURE,
    CLASS_SAVE_REOPEN_FAILURE,
)
from freecad_mcp.app.workflows import execute_workflow
from freecad_mcp.app.workflow_contracts import WorkflowStepRequest
from freecad_mcp.config import Settings

__all__ = [
    "MethodAScenario",
    "MethodAResult",
    "MethodAStep",
    "run_method_a_scenario",
    "run_all_method_a_scenarios",
    "M20_4A_SCENARIOS",
    "M20_4A_FIXTURES",
]

# ---------------------------------------------------------------------------
# Scenario fixtures (exact parameters from verified production ops)
# ---------------------------------------------------------------------------

M20_4A_FIXTURES: dict[str, dict[str, Any]] = {
    "b1_box": {
        "fixture_id": "b1_box",
        "goal": "Create a Part::Box 40x30x8 and validate geometry.",
        "expected_volume_mm3": 9600.0,
        "expected_bbox_mm": (40.0, 30.0, 8.0),
        "volume_tolerance_pct": 1.0,
        "bbox_tolerance_mm": 0.1,
        "notes": "Standalone Part::Box; no PartDesign Body. collect_cad_state uses no-Body fallback path.",
    },
    "b2_cyl": {
        "fixture_id": "b2_cyl",
        "goal": "Create a Part::Cylinder r=20 h=15 and validate geometry.",
        "expected_volume_mm3": math.pi * 20.0**2 * 15.0,
        "expected_bbox_mm": (40.0, 40.0, 15.0),
        "volume_tolerance_pct": 1.0,
        "bbox_tolerance_mm": 0.1,
        "notes": "Standalone Part::Cylinder; no PartDesign Body. collect_cad_state uses no-Body fallback path.",
    },
    "b3_box_hole": {
        "fixture_id": "b3_box_hole",
        "goal": "Body -> Sketch -> Pad -> Sketch -> Pocket: box 50x40x10 with through-hole r=5 at (10, 0), base rectangle centered at the origin.",
        "expected_volume_mm3": 50.0 * 40.0 * 10.0 - math.pi * 5.0**2 * 10.0,
        "expected_bbox_mm": (50.0, 40.0, 10.0),
        "volume_tolerance_pct": 1.0,
        "bbox_tolerance_mm": 0.1,
        "notes": "Genuine PartDesign Body->Sketch->Pad->Sketch->Pocket sequence. Base rectangle centered at origin (x=-25, y=-20, w=50, h=40); hole circle at (10, 0) r=5 fully inside the pad face. Pocket cuts +Z (reversed=True) from the sketch plane at Z=0 through the pad to Z=10, producing a through-hole matching the original Method B B3 target.",
    },
    "b4_cyl_hole_pattern": {
        "fixture_id": "b4_cyl_hole_pattern",
        "goal": "Body -> Sketch -> Pad -> Sketch -> Pocket -> PolarPattern: cylinder r=30 h=12 with 6 through-holes r=3 at radius 18 around Body.Origin.Z_Axis.",
        "expected_volume_mm3": math.pi * 30.0**2 * 12.0 - 6 * math.pi * 3.0**2 * 12.0,
        "expected_bbox_mm": (60.0, 60.0, 12.0),
        "volume_tolerance_pct": 1.5,
        "bbox_tolerance_mm": 0.1,
        "notes": "Genuine PartDesign PolarPattern around Body.Origin.Z_Axis. Fully verified by test_real_freecad_polar_pattern_b4_with_explicit_axis.",
    },
    "b5_box_fillet": {
        "fixture_id": "b5_box_fillet",
        "goal": "Body -> Sketch -> Pad -> Fillet: box 40x30x10 with 4 vertical edges filleted r=2.",
        "expected_volume_mm3": 40.0 * 30.0 * 10.0 - 4 * (2.0**2 - math.pi * 2.0**2 / 4.0) * 10.0,
        "expected_bbox_mm": (40.0, 30.0, 10.0),
        "volume_tolerance_pct": 1.0,
        "bbox_tolerance_mm": 0.1,
        "notes": "Genuine PartDesign Body->Sketch->Pad->Fillet sequence. Vertical edge indices [1,2,5,8] determined from real FreeCAD Pad shape probing.",
    },
}

# ---------------------------------------------------------------------------
# Scenario step definitions
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MethodAStep:
    operation: str
    parameters: dict[str, Any]
    label: str | None = None
    validate_after: bool = False


# Exact workflow steps per scenario, matching verified production operation
# sequences.  document_id and workspace are injected by the harness at runtime.
M20_4A_STEPS: dict[str, list[MethodAStep]] = {
    "b1_box": [
        MethodAStep("create_document", {}, label="create document", validate_after=False),
        MethodAStep(
            "create_box",
            {"object_name": "Box1", "length": 40.0, "width": 30.0, "height": 8.0, "x": 0.0, "y": 0.0, "z": 0.0},
            label="create box",
            validate_after=True,
        ),
        MethodAStep("validate", {}, label="validate final model", validate_after=True),
    ],
    "b2_cyl": [
        MethodAStep("create_document", {}, label="create document"),
        MethodAStep(
            "create_cylinder",
            {"object_name": "Cyl1", "radius": 20.0, "height": 15.0, "x": 0.0, "y": 0.0, "z": 0.0},
            label="create cylinder",
            validate_after=True,
        ),
        MethodAStep("validate", {}, label="validate final model", validate_after=True),
    ],
    "b3_box_hole": [
        MethodAStep("create_document", {}, label="create document"),
        MethodAStep("create_body", {"body_name": "Body"}, label="create body"),
        MethodAStep(
            "create_sketch", {"sketch_name": "SketchBase"}, label="create base sketch"
        ),
        MethodAStep(
            "sketch_add_rectangle",
            {"sketch_name": "SketchBase", "x": -25.0, "y": -20.0, "width": 50.0, "height": 40.0},
            label="add base rectangle centered at origin",
        ),
        MethodAStep(
            "sketch_pad",
            {"sketch_name": "SketchBase", "length": 10.0, "reversed": False},
            label="create base pad",
            validate_after=True,
        ),
        MethodAStep(
            "create_sketch", {"sketch_name": "SketchHole"}, label="create hole sketch"
        ),
        MethodAStep(
            "sketch_add_circle",
            {"sketch_name": "SketchHole", "center_x": 10.0, "center_y": 0.0, "radius": 5.0},
            label="add hole circle at (10, 0)",
        ),
        MethodAStep(
            "sketch_pocket",
            {"sketch_name": "SketchHole", "length": 10.0, "reversed": True},
            label="create through pocket",
            validate_after=True,
        ),
        MethodAStep("validate", {}, label="validate final model", validate_after=True),
    ],
    "b4_cyl_hole_pattern": [
        MethodAStep("create_document", {}, label="create document"),
        MethodAStep("create_body", {"body_name": "Body"}, label="create body"),
        MethodAStep(
            "create_sketch", {"sketch_name": "Sketch1"}, label="create base sketch"
        ),
        MethodAStep(
            "sketch_add_circle",
            {"sketch_name": "Sketch1", "center_x": 0.0, "center_y": 0.0, "radius": 30.0},
            label="add base circle",
        ),
        MethodAStep(
            "sketch_pad",
            {"sketch_name": "Sketch1", "length": 12.0, "reversed": False},
            label="create base pad",
            validate_after=True,
        ),
        MethodAStep(
            "create_sketch", {"sketch_name": "Sketch2"}, label="create hole sketch"
        ),
        MethodAStep(
            "sketch_add_circle",
            {"sketch_name": "Sketch2", "center_x": 18.0, "center_y": 0.0, "radius": 3.0},
            label="add hole circle",
        ),
        MethodAStep(
            "sketch_pocket",
            {"sketch_name": "Sketch2", "length": 12.0, "reversed": True},
            label="create through pocket",
            validate_after=True,
        ),
        MethodAStep(
            "partdesign_polar_pattern",
            {
                "object_name": "Pocket",
                "axis": "Z_Axis",
                "angle": 360.0,
                "occurrences": 6,
                "axis_reference": "Body.Origin.Z_Axis",
            },
            label="polar pattern around Body.Origin.Z_Axis",
            validate_after=True,
        ),
        MethodAStep("validate", {}, label="validate final model", validate_after=True),
    ],
    "b5_box_fillet": [
        MethodAStep("create_document", {}, label="create document"),
        MethodAStep("create_body", {"body_name": "Body"}, label="create body"),
        MethodAStep(
            "create_sketch", {"sketch_name": "SketchBase"}, label="create base sketch"
        ),
        MethodAStep(
            "sketch_add_rectangle",
            {"sketch_name": "SketchBase", "x": 0.0, "y": 0.0, "width": 40.0, "height": 30.0},
            label="add base rectangle",
        ),
        MethodAStep(
            "sketch_pad",
            {"sketch_name": "SketchBase", "length": 10.0, "reversed": False},
            label="create base pad",
            validate_after=True,
        ),
        MethodAStep(
            "partdesign_fillet",
            {"object_name": "Pad", "edge_indices": [1, 2, 5, 8], "radius": 2.0},
            label="fillet 4 vertical edges r=2",
            validate_after=True,
        ),
        MethodAStep("validate", {}, label="validate final model", validate_after=True),
    ],
}

# ---------------------------------------------------------------------------
# Scenario dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MethodAScenario:
    """One Method A benchmark scenario with exact step definitions."""

    scenario_id: str
    expected_volume_mm3: float
    expected_bbox_mm: tuple[float, float, float]
    volume_tolerance_pct: float
    bbox_tolerance_mm: float
    steps: list[MethodAStep]
    notes: str = ""

    def to_workflow_requests(self, document_id: str, workspace: str) -> list[dict[str, Any]]:
        """Convert steps to WorkflowStepRequest-compatible parameter dicts.

        ``document_id`` and ``workspace`` are injected into every step's
        parameters so each operation writes to the isolated benchmark artifact
        path ``<workspace>/<document_id>.fcstd``.
        """
        requests: list[dict[str, Any]] = []
        for step in self.steps:
            params = dict(step.parameters)
            params["document_id"] = document_id
            params["workspace"] = workspace
            requests.append(
                {
                    "operation": step.operation,
                    "parameters": params,
                    "label": step.label,
                    "validate_after": step.validate_after,
                }
            )
        return requests

    @property
    def mutating_step_count(self) -> int:
        """Count of steps that mutate CAD state (create_* and feature ops).

        Excludes read-only validation/inspection steps. ``create_document``
        is counted because it persists an empty artifact to disk.
        """
        non_mutating = {"validate", "list_objects", "get_document_hierarchy", "inspect_object"}
        return sum(1 for s in self.steps if s.operation not in non_mutating)

    @property
    def total_step_count(self) -> int:
        return len(self.steps)


def _scenario_from_fixture(fixture_id: str) -> MethodAScenario:
    fixture = M20_4A_FIXTURES[fixture_id]
    steps = M20_4A_STEPS[fixture_id]
    return MethodAScenario(
        scenario_id=fixture_id,
        expected_volume_mm3=fixture["expected_volume_mm3"],
        expected_bbox_mm=fixture["expected_bbox_mm"],
        volume_tolerance_pct=fixture["volume_tolerance_pct"],
        bbox_tolerance_mm=fixture["bbox_tolerance_mm"],
        steps=steps,
        notes=fixture["notes"],
    )


M20_4A_SCENARIOS: dict[str, MethodAScenario] = {
    fid: _scenario_from_fixture(fid) for fid in M20_4A_FIXTURES
}


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


@dataclass
class MethodAResult:
    """Structured result for one Method A benchmark scenario."""

    scenario_id: str
    goal: dict[str, Any]
    expected_volume_mm3: float
    expected_bbox_mm: tuple[float, float, float]
    workflow_status: str
    workflow_ok: bool
    workflow_completed_steps: int
    workflow_total_steps: int
    workflow_cad_mutating_steps: int
    artifact_path: str | None
    artifact_written: bool
    geometry_validation: BenchmarkValidation
    save_reopen: BenchmarkSaveReopen
    classification: BenchmarkClassification
    workflow_duration_seconds: float
    geometry_duration_seconds: float
    reopen_duration_seconds: float
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "goal": self.goal,
            "expected_volume_mm3": self.expected_volume_mm3,
            "expected_bbox_mm": list(self.expected_bbox_mm),
            "workflow_status": self.workflow_status,
            "workflow_ok": self.workflow_ok,
            "workflow_completed_steps": self.workflow_completed_steps,
            "workflow_total_steps": self.workflow_total_steps,
            "workflow_cad_mutating_steps": self.workflow_cad_mutating_steps,
            "artifact_path": self.artifact_path,
            "artifact_written": self.artifact_written,
            "geometry_validation": self.geometry_validation.to_dict(),
            "save_reopen": self.save_reopen.to_dict(),
            "classification": self.classification,
            "workflow_duration_seconds": round(self.workflow_duration_seconds, 3),
            "geometry_duration_seconds": round(self.geometry_duration_seconds, 3),
            "reopen_duration_seconds": round(self.reopen_duration_seconds, 3),
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# Scenario runner
# ---------------------------------------------------------------------------


def run_method_a_scenario(
    scenario: MethodAScenario,
    *,
    workspace: str | None = None,
    document_id: str | None = None,
    bridge_factory: Callable[[], Any] | None = None,
    validate_reopen_timeout: float | None = None,
) -> MethodAResult:
    """Run one Method A benchmark scenario end-to-end.

    Orchestrates:
    1. Resolve an isolated artifact path inside the workspace.
    2. Execute the deterministic workflow via ``run_workflow``.
    3. Collect measured final geometry via ``collect_cad_state``.
    4. Independently validate measured geometry vs analytic expected values.
    5. Validate the exact saved artifact via ``validate_reopen`` in a fresh process.
    6. Classify the result.

    Args:
        scenario: The scenario to run.
        workspace: Workspace root.  ``None`` falls back to env/default.
        document_id: Document identifier.  ``None`` uses the scenario id.
        bridge_factory: Callable returning a ``FreeCadBridge`` for reopen validation.
        validate_reopen_timeout: Per-call timeout for ``validate_reopen``.

    Returns:
        A :class:`MethodAResult`.
    """
    doc_id = document_id or scenario.scenario_id
    normalized = ws_mod.validate_document_id(doc_id)

    # 1. Resolve isolated artifact path.
    artifact_path = resolve_artifact_path(workspace, doc_id)
    ws_str = str(artifact_path.parent)

    # 2. Execute deterministic workflow via execute_workflow + bridge.
    step_requests = scenario.to_workflow_requests(doc_id, ws_str)
    t0 = time.monotonic()
    try:
        bridge = bridge_factory() if bridge_factory else FreeCadBridge.from_settings(Settings())

        def op_runner(op: str, op_params: dict[str, Any]) -> dict[str, Any]:
            from freecad_mcp.app.contracts import BuildRequest
            from freecad_mcp.app.direct import DirectBackend

            result = DirectBackend(bridge).execute(BuildRequest(op, op_params))
            return dict(result.data or {})

        workflow_result = execute_workflow(
            document_id=doc_id,
            steps=[
                WorkflowStepRequest(
                    operation=req["operation"],
                    parameters=req["parameters"],
                    label=req.get("label"),
                    validate_after=req.get("validate_after", False),
                )
                for req in step_requests
            ],
            workspace=ws_str,
            op_runner=op_runner,
        )
        workflow_duration = time.monotonic() - t0
    except Exception as exc:  # noqa: BLE001
        workflow_duration = time.monotonic() - t0
        workflow_result = None

    workflow_ok = bool(workflow_result and getattr(workflow_result, "ok", False))
    workflow_status = getattr(workflow_result, "status", "failed") if workflow_result else "failed"
    workflow_completed_steps = getattr(workflow_result, "completed_steps", 0) if workflow_result else 0
    workflow_total_steps = getattr(workflow_result, "total_steps", len(scenario.steps)) if workflow_result else len(scenario.steps)

    artifact_written = artifact_path.is_file()
    artifact_path_str = str(artifact_path) if artifact_written else None

    # 3. Collect measured final geometry via collect_cad_state.
    t0 = time.monotonic()
    shape_info: Mapping[str, Any] | None = None
    geometry_duration = 0.0
    try:
        bridge = bridge_factory() if bridge_factory else FreeCadBridge.from_settings(Settings())
        collector = CadStateCollector(bridge)
        cad_state = collector.collect(doc_id, ws_str)
        geometry_duration = time.monotonic() - t0
        shape_info = {
            "valid": cad_state.shape.valid,
            "volume": cad_state.shape.volume,
            "bbox": list(cad_state.shape.bbox) if cad_state.shape.bbox else None,
            "n_solids": cad_state.shape.n_solids,
            "n_faces": cad_state.shape.n_faces,
            "n_edges": cad_state.shape.n_edges,
        }
    except Exception as exc:  # noqa: BLE001
        geometry_duration = time.monotonic() - t0
        shape_info = None

    # 4. Independent geometry validation vs analytic expected values.
    validation = validate_geometry(
        shape_info,
        scenario.expected_volume_mm3,
        scenario.expected_bbox_mm,
        volume_tolerance_pct=scenario.volume_tolerance_pct,
        bbox_tolerance_mm=scenario.bbox_tolerance_mm,
        source="collect_cad_state",
    )

    # 5. Save/reopen via existing bridge (fresh process).
    t0 = time.monotonic()
    save_reopen = BenchmarkSaveReopen()
    save_reopen.attempted = True
    save_reopen.saved_path = artifact_path_str if artifact_written else None
    save_reopen.artifact_written = artifact_written

    reopen_duration = 0.0
    if artifact_written:
        try:
            from freecad_mcp.app.contracts import BuildRequest
            from freecad_mcp.app.direct import DirectBackend

            bridge = bridge_factory() if bridge_factory else FreeCadBridge.from_settings(Settings())
            params: dict[str, Any] = {"document_id": normalized, "workspace": ws_str}
            result = DirectBackend(bridge).execute(BuildRequest("validate_reopen", params, validate_reopen_timeout))
            reopen_duration = time.monotonic() - t0
            payload = result.data or {}
            if result.ok and payload.get("ok"):
                save_reopen.reopened_in_fresh_process = True
                save_reopen.reopen_shape_valid = bool(payload.get("all_passed", False))
                save_reopen.reopen_solid_count = payload.get("object_count")
                save_reopen.reopen_matches_in_memory = bool(payload.get("all_passed", False))
            else:
                save_reopen.error = str(payload.get("error", "validate_reopen failed"))
        except Exception as exc:  # noqa: BLE001
            reopen_duration = time.monotonic() - t0
            save_reopen.error = f"validate_reopen setup failed: {exc}"
    else:
        reopen_duration = time.monotonic() - t0
        save_reopen.error = "artifact was not written"

    save_reopen_passed: bool | None = None
    if save_reopen.reopened_in_fresh_process:
        save_reopen_passed = bool(save_reopen.reopen_matches_in_memory)

    # 6. Classify.
    classification = classify_result(
        episode_status=workflow_status,
        episode_success=workflow_ok,
        validation_passed=validation.checks_passed,
        save_reopen_attempted=save_reopen.attempted,
        save_reopen_passed=save_reopen_passed,
    )

    notes_parts: list[str] = []
    if validation.checks_failed:
        notes_parts.append("independent validation failed: " + "; ".join(validation.checks_failed))
    elif validation.volume_mm3 is not None and scenario.expected_volume_mm3:
        notes_parts.append(f"volume within {validation.volume_error_pct:.3f}% of expected")
    if scenario.notes:
        notes_parts.append(scenario.notes)

    return MethodAResult(
        scenario_id=scenario.scenario_id,
        goal=M20_4A_FIXTURES[scenario.scenario_id]["goal"],
        expected_volume_mm3=scenario.expected_volume_mm3,
        expected_bbox_mm=scenario.expected_bbox_mm,
        workflow_status=workflow_status,
        workflow_ok=workflow_ok,
        workflow_completed_steps=workflow_completed_steps,
        workflow_total_steps=workflow_total_steps,
        workflow_cad_mutating_steps=scenario.mutating_step_count,
        artifact_path=artifact_path_str,
        artifact_written=artifact_written,
        geometry_validation=validation,
        save_reopen=save_reopen,
        classification=classification,
        workflow_duration_seconds=workflow_duration,
        geometry_duration_seconds=geometry_duration,
        reopen_duration_seconds=reopen_duration,
        notes="; ".join(notes_parts),
    )


def run_all_method_a_scenarios(
    *,
    workspace: str | None = None,
    bridge_factory: Callable[[], Any] | None = None,
    validate_reopen_timeout: float | None = None,
) -> dict[str, MethodAResult]:
    """Run all five Method A scenarios sequentially.

    Returns a dict mapping scenario_id to :class:`MethodAResult`.
    """
    results: dict[str, MethodAResult] = {}
    for scenario_id in sorted(M20_4A_SCENARIOS):
        scenario = M20_4A_SCENARIOS[scenario_id]
        results[scenario_id] = run_method_a_scenario(
            scenario,
            workspace=workspace,
            bridge_factory=bridge_factory,
            validate_reopen_timeout=validate_reopen_timeout,
        )
    return results
