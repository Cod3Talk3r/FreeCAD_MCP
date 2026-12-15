"""Focused unit tests for M20 Phase 4C Method A Benchmark Harness.

Mocks workflow execution, CAD state collection, artifact validation, and
failure cases.  Does NOT run actual B1-B5 benchmarks or require real FreeCAD.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from freecad_mcp.integrations.taiga.benchmark_method_a import (
    M20_4A_FIXTURES,
    M20_4A_SCENARIOS,
    M20_4A_STEPS,
    MethodAResult,
    MethodAScenario,
    MethodAStep,
    run_method_a_scenario,
)
from freecad_mcp.integrations.taiga.benchmark import (
    CLASS_GEOMETRY_QUALITY_FAILURE,
    CLASS_GEOMETRY_SUCCESS,
    CLASS_RUNTIME_FAILURE,
    CLASS_SAVE_REOPEN_FAILURE,
    BenchmarkSaveReopen,
    BenchmarkValidation,
    classify_result,
    resolve_artifact_path,
    validate_geometry,
)
from freecad_mcp.app.contracts import ApplicationError, BuildResult


def _make_bridge_factory():
    return mock.MagicMock(return_value=mock.MagicMock())


# ---------------------------------------------------------------------------
# Fixture / scenario data tests
# ---------------------------------------------------------------------------


def test_all_five_scenarios_have_fixtures():
    assert set(M20_4A_FIXTURES.keys()) == {
        "b1_box",
        "b2_cyl",
        "b3_box_hole",
        "b4_cyl_hole_pattern",
        "b5_box_fillet",
    }
    for fid, fx in M20_4A_FIXTURES.items():
        assert fx["fixture_id"] == fid
        assert fx["goal"]
        assert fx["expected_volume_mm3"] is not None
        assert fx["expected_bbox_mm"] is not None
        assert fx["volume_tolerance_pct"] > 0
        assert fx["bbox_tolerance_mm"] > 0


def test_scenario_step_counts():
    expected_steps = {
        "b1_box": 3,
        "b2_cyl": 3,
        "b3_box_hole": 9,
        "b4_cyl_hole_pattern": 10,
        "b5_box_fillet": 7,
    }
    for fid, total in expected_steps.items():
        scenario = M20_4A_SCENARIOS[fid]
        assert scenario.total_step_count == total, f"{fid}: {scenario.total_step_count} != {total}"


def test_scenario_mutating_step_counts():
    expected_mutating = {
        "b1_box": 2,
        "b2_cyl": 2,
        "b3_box_hole": 8,
        "b4_cyl_hole_pattern": 9,
        "b5_box_fillet": 6,
    }
    for fid, mutating in expected_mutating.items():
        scenario = M20_4A_SCENARIOS[fid]
        assert scenario.mutating_step_count == mutating, (
            f"{fid}: {scenario.mutating_step_count} != {mutating}"
        )


def test_scenario_workflow_requests_inject_document_and_workspace():
    scenario = M20_4A_SCENARIOS["b1_box"]
    requests = scenario.to_workflow_requests("my_doc", "/tmp/workspace")
    for req in requests:
        assert req["parameters"]["document_id"] == "my_doc"
        assert req["parameters"]["workspace"] == "/tmp/workspace"


def test_b3_hole_center_is_safe_inside_pad():
    hole_steps = [
        s for s in M20_4A_STEPS["b3_box_hole"] if s.operation == "sketch_add_circle"
    ]
    assert len(hole_steps) == 1
    assert hole_steps[0].parameters["center_x"] == 10.0
    assert hole_steps[0].parameters["center_y"] == 0.0
    assert hole_steps[0].parameters["radius"] == 5.0


def test_b3_base_rectangle_is_centered_at_origin():
    rect_steps = [
        s for s in M20_4A_STEPS["b3_box_hole"] if s.operation == "sketch_add_rectangle"
    ]
    assert len(rect_steps) == 1
    p = rect_steps[0].parameters
    assert p["x"] == -25.0
    assert p["y"] == -20.0
    assert p["width"] == 50.0
    assert p["height"] == 40.0


def test_b3_pocket_direction_matches_through_hole():
    pocket_steps = [
        s for s in M20_4A_STEPS["b3_box_hole"] if s.operation == "sketch_pocket"
    ]
    assert len(pocket_steps) == 1
    p = pocket_steps[0].parameters
    assert p["length"] == 10.0
    assert p["reversed"] is True


def test_b4_uses_body_origin_z_axis():
    pattern_steps = [
        s for s in M20_4A_STEPS["b4_cyl_hole_pattern"]
        if s.operation == "partdesign_polar_pattern"
    ]
    assert len(pattern_steps) == 1
    p = pattern_steps[0].parameters
    assert p["axis_reference"] == "Body.Origin.Z_Axis"
    assert p["angle"] == 360.0
    assert p["occurrences"] == 6
    assert p["object_name"] == "Pocket"


def test_b5_uses_verified_vertical_edge_indices():
    fillet_steps = [
        s for s in M20_4A_STEPS["b5_box_fillet"]
        if s.operation == "partdesign_fillet"
    ]
    assert len(fillet_steps) == 1
    p = fillet_steps[0].parameters
    assert p["edge_indices"] == [1, 2, 5, 8]
    assert p["radius"] == 2.0
    assert p["object_name"] == "Pad"


# ---------------------------------------------------------------------------
# Mocked end-to-end scenario tests
# ---------------------------------------------------------------------------


def _make_workflow_result(ok=True, status="completed", completed_steps=2, total_steps=3):
    return SimpleNamespace(
        ok=ok,
        status=status,
        document_id="b1_box",
        workspace_root="/tmp/ws",
        total_steps=total_steps,
        completed_steps=completed_steps,
        steps=[],
        error=None,
        artifact_ref=None,
    )


def _make_collect_state_result(valid=True, volume=9600.0, bbox=(40.0, 30.0, 8.0), n_solids=1):
    shape = SimpleNamespace(
        valid=valid,
        volume=volume,
        bbox=list(bbox),
        n_solids=n_solids,
        n_faces=6,
        n_edges=12,
        area=None,
    )
    return SimpleNamespace(
        source="freecad_live",
        doc_open=True,
        workbench=None,
        edit=None,
        has_body=False,
        undo_available=None,
        tree=[],
        selection=[],
        recent=[],
        events=[],
        shape=shape,
        shape_available=True,
        shape_source="Box1",
        recent_flags=[],
        unavailable_fields=[],
        collected_at="2026-01-01T00:00:00Z",
    )


def _make_build_request_result(ok=True, all_passed=True, object_count=1, error=None):
    data = {"ok": ok, "all_passed": all_passed, "object_count": object_count}
    if error:
        data["error"] = error
    return SimpleNamespace(ok=ok, data=data)


def test_run_method_a_scenario_success(monkeypatch, tmp_path):
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = _make_build_request_result(ok=True, all_passed=True)
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.scenario_id == "b1_box"
    assert result.workflow_ok is True
    assert result.workflow_status == "completed"
    assert result.classification == CLASS_GEOMETRY_SUCCESS
    assert result.artifact_written is True
    assert result.save_reopen.reopened_in_fresh_process is True
    assert result.save_reopen.reopen_shape_valid is True
    assert result.geometry_validation.checks_passed is True
    assert result.geometry_validation.volume_mm3 == 9600.0
    assert result.geometry_validation.bbox_mm == [40.0, 30.0, 8.0]
    assert result.geometry_validation.solid_count == 1
    assert result.workflow_duration_seconds >= 0
    assert result.geometry_duration_seconds >= 0
    assert result.reopen_duration_seconds >= 0


def test_run_method_a_scenario_workflow_failure(monkeypatch, tmp_path):
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(
        return_value=_make_workflow_result(ok=False, status="child_process_failure", completed_steps=0)
    )
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = _make_build_request_result(ok=True, all_passed=True)
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.workflow_ok is False
    assert result.classification == CLASS_RUNTIME_FAILURE


def test_run_method_a_scenario_geometry_failure(monkeypatch, tmp_path):
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result(volume=9000.0))
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = _make_build_request_result(ok=True, all_passed=True)
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.workflow_ok is True
    assert result.classification == CLASS_GEOMETRY_QUALITY_FAILURE
    assert result.geometry_validation.checks_passed is False
    assert "volume" in str(result.geometry_validation.checks_failed).lower()


def test_run_method_a_scenario_reopen_failure(monkeypatch, tmp_path):
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = _make_build_request_result(ok=True, all_passed=False, error="reopen error")
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.classification == CLASS_SAVE_REOPEN_FAILURE
    assert result.save_reopen.reopened_in_fresh_process is True
    assert result.save_reopen.reopen_shape_valid is False
    assert result.save_reopen.reopen_matches_in_memory is False


def test_validate_reopen_success_unwrapped_result(monkeypatch, tmp_path):
    """Successful validate_reopen with unwrapped payload (no top-level 'ok' field)."""
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    # Unwrapped payload: real DirectBackend strips the envelope 'ok' field.
    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = BuildResult(
        ok=True,
        status="completed",
        data={"all_passed": True, "object_count": 1},
    )
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.workflow_ok is True
    assert result.classification == CLASS_GEOMETRY_SUCCESS
    assert result.save_reopen.reopened_in_fresh_process is True
    assert result.save_reopen.reopen_shape_valid is True
    assert result.save_reopen.reopen_solid_count == 1
    assert result.save_reopen.reopen_matches_in_memory is True
    assert result.save_reopen.error is None


def test_validate_reopen_explicit_failure_result(monkeypatch, tmp_path):
    """validate_reopen returns ok=False (explicit failure result)."""
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = BuildResult(
        ok=False,
        status="failed",
        data={},
        error=ApplicationError(message="reopen failed", error_type="Error"),
    )
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.workflow_ok is True
    assert result.save_reopen.reopened_in_fresh_process is False
    assert result.save_reopen.reopen_shape_valid is None
    assert result.save_reopen.reopen_matches_in_memory is None
    assert "reopen failed" in (result.save_reopen.error or "")


def test_validate_reopen_malformed_incomplete_result(monkeypatch, tmp_path):
    """validate_reopen returns ok=True but an empty/incomplete payload."""
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dummy")
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    mock_backend.execute.return_value = BuildResult(
        ok=True,
        status="completed",
        data={},
    )
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.workflow_ok is True
    assert result.save_reopen.reopened_in_fresh_process is True
    assert result.save_reopen.reopen_shape_valid is False
    assert result.save_reopen.reopen_matches_in_memory is False


def test_run_method_a_scenario_no_artifact(monkeypatch, tmp_path):
    workspace = str(tmp_path / "ws")

    mock_workflow = mock.MagicMock(return_value=_make_workflow_result(ok=False, status="failed"))
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.execute_workflow",
        mock_workflow,
    )

    def fake_resolve(ws, doc_id):
        p = Path(ws) / "benchmarks" / "run123" / f"{doc_id}.fcstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.resolve_artifact_path",
        fake_resolve,
    )

    mock_collect = mock.MagicMock(return_value=_make_collect_state_result())
    monkeypatch.setattr(
        "freecad_mcp.integrations.taiga.benchmark_method_a.CadStateCollector.collect",
        mock_collect,
    )

    mock_backend = mock.MagicMock()
    monkeypatch.setattr(
        "freecad_mcp.app.direct.DirectBackend",
        lambda bridge: mock_backend,
    )

    result = run_method_a_scenario(
        M20_4A_SCENARIOS["b1_box"], workspace=workspace,
        bridge_factory=_make_bridge_factory(),
    )

    assert result.artifact_written is False
    assert result.save_reopen.artifact_written is False
    assert result.save_reopen.reopened_in_fresh_process is False


def test_result_to_dict_contains_all_fields():
    scenario = M20_4A_SCENARIOS["b1_box"]
    result = MethodAResult(
        scenario_id="b1_box",
        goal={"kind": "base_box", "params": {"w": 40.0, "d": 30.0, "h": 8.0}},
        expected_volume_mm3=9600.0,
        expected_bbox_mm=(40.0, 30.0, 8.0),
        workflow_status="completed",
        workflow_ok=True,
        workflow_completed_steps=2,
        workflow_total_steps=3,
        workflow_cad_mutating_steps=2,
        artifact_path="/tmp/ws/benchmarks/run123/b1_box.fcstd",
        artifact_written=True,
        geometry_validation=BenchmarkValidation(
            shape_valid=True, solid_count=1, volume_mm3=9600.0,
            volume_expected_mm3=9600.0, bbox_mm=[40.0, 30.0, 8.0],
            bbox_expected_mm=[40.0, 30.0, 8.0], bbox_ok=True,
            checks_passed=True, checks_failed=[], source="collect_cad_state",
        ),
        save_reopen=BenchmarkSaveReopen(
            attempted=True, saved_path="/tmp/ws/benchmarks/run123/b1_box.fcstd",
            artifact_written=True, reopened_in_fresh_process=True,
            reopen_shape_valid=True, reopen_solid_count=1,
            reopen_matches_in_memory=True,
        ),
        classification=CLASS_GEOMETRY_SUCCESS,
        workflow_duration_seconds=1.5,
        geometry_duration_seconds=0.3,
        reopen_duration_seconds=0.8,
        notes="volume within 0.000% of expected",
    )
    d = result.to_dict()
    assert d["scenario_id"] == "b1_box"
    assert d["workflow_ok"] is True
    assert d["classification"] == CLASS_GEOMETRY_SUCCESS
    assert d["geometry_validation"]["checks_passed"] is True
    assert d["save_reopen"]["reopened_in_fresh_process"] is True
    assert d["workflow_duration_seconds"] == 1.5
    assert d["geometry_duration_seconds"] == 0.3
    assert d["reopen_duration_seconds"] == 0.8
    assert d["workflow_cad_mutating_steps"] == 2


# ---------------------------------------------------------------------------
# Reuse of existing validation/classify utilities
# ---------------------------------------------------------------------------


def test_reuses_existing_validate_geometry():
    from freecad_mcp.integrations.taiga.benchmark_method_a import validate_geometry as reused
    assert reused is validate_geometry


def test_reuses_existing_classify_result():
    from freecad_mcp.integrations.taiga.benchmark_method_a import classify_result as reused
    assert reused is classify_result


def test_reuses_existing_resolve_artifact_path():
    from freecad_mcp.integrations.taiga.benchmark_method_a import resolve_artifact_path as reused
    assert reused is resolve_artifact_path
