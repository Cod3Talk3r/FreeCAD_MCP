"""Focused tests for workflow geometry-failure classification, counters,
recovery, and revision/persistence behavior."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from freecad_mcp.app.workflow_contracts import WorkflowStepRequest
from freecad_mcp.app.workflows import _is_geometry_error, execute_workflow
from freecad_mcp.freecad_bridge import FreeCadOperationError
from freecad_mcp.freecad_bridge import workspace as ws_mod


def _write_meta(workspace: Path, doc_id: str, revision: int) -> None:
    ws = ws_mod.Workspace(root=workspace)
    ws_mod.write_meta(ws.meta_path(doc_id), {"document_id": doc_id, "revision": revision})


def _read_revision(workspace: Path, doc_id: str) -> int | None:
    ws = ws_mod.Workspace(root=workspace)
    return ws_mod.read_meta(ws.meta_path(doc_id)).get("revision")


def _geometry_failure(code: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "op": "boolean_cut",
        "error": {"message": message, "error_type": code, "error_code": code},
    }


def _make_runner(
    responses: dict[str, Any] | None = None,
    *,
    call_log: list[tuple[str, dict[str, Any]]] | None = None,
    restored_revision: int = 7,
    validate_all_valid: bool = True,
    restore_ok: bool = True,
) -> Any:
    responses = responses or {}

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if call_log is not None:
            call_log.append((op, dict(params)))
        if op == "list_objects":
            return {
                "document_id": params["document_id"],
                "objects": [{"name": "Box", "type": "Part::Box"}],
                "meta": {},
            }
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": [{"name": "Box"}]}
        if op == "validate":
            return {
                "document_id": params["document_id"],
                "all_valid": validate_all_valid,
                "objects": [{"name": "Box", "valid": validate_all_valid}],
            }
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 7}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {"revision": 7}}
        if op == "restore_snapshot":
            if not restore_ok:
                return {"ok": False, "op": op, "error": "snapshot not found"}
            return {
                "ok": True,
                "op": op,
                "result": {
                    "restored_revision": restored_revision,
                    "preservation_snapshot": {"revision": 8},
                },
            }
        if op in responses:
            return responses[op]
        return {"ok": True, "op": op, "result": {"done": op}}

    return runner


def _write_real_document(workspace: Path, doc_id: str, revision: int, content: str) -> None:
    ws = ws_mod.Workspace(root=workspace)
    ws.document_path(doc_id).write_bytes(content.encode("utf-8"))
    ws_mod.write_meta(ws.meta_path(doc_id), {"document_id": doc_id, "revision": revision})


def _read_document_bytes(workspace: Path, doc_id: str) -> bytes:
    ws = ws_mod.Workspace(root=workspace)
    return ws.document_path(doc_id).read_bytes()


def _real_workspace_runner(
    workspace: Path,
    doc_id: str,
    *,
    call_log: list[tuple[str, dict[str, Any]]] | None = None,
) -> Any:
    """Runner whose save/snapshot/restore calls use the real workspace helpers.

    The boolean operation reports a strict rejection but does not modify the
    on-disk artifact, mirroring an unsaved in-memory rejection. Save/snapshot/
    restore therefore exercise real file persistence and revision bookkeeping.
    """
    ws = ws_mod.Workspace(root=workspace)

    def _current_revision() -> int:
        return int(ws_mod.read_meta(ws.meta_path(doc_id)).get("revision", 0))

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if call_log is not None:
            call_log.append((op, dict(params)))
        if op == "save_document":
            revision = _current_revision() + 1
            ws.document_path(doc_id).write_bytes(f"saved-rev{revision}".encode("utf-8"))
            ws_mod.write_meta(ws.meta_path(doc_id), {"document_id": doc_id, "revision": revision})
            return {"ok": True, "op": op, "result": {"revision": revision}}
        if op == "create_snapshot":
            return ws_mod.create_snapshot(ws, doc_id, _current_revision())
        if op == "restore_snapshot":
            return ws_mod.restore_snapshot(ws, doc_id, int(params["revision"]))
        if op == "boolean_cut":
            return _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")
        if op == "list_objects":
            return {
                "document_id": doc_id,
                "objects": [{"name": "Box", "type": "Part::Box"}],
                "meta": {},
            }
        if op == "get_document_hierarchy":
            return {"document_id": doc_id, "hierarchy": [{"name": "Box"}]}
        if op == "validate":
            return {
                "document_id": doc_id,
                "all_valid": True,
                "objects": [{"name": "Box", "valid": True}],
            }
        return {"ok": True, "op": op, "result": {"done": op}}

    return runner


def _boolean_cut_request(**overrides: Any) -> WorkflowStepRequest:
    parameters = {
        "base_object": "Box1",
        "tool_object": "Tool1",
        "validation_mode": "strict",
    }
    parameters.update(overrides.pop("parameters", {}))
    return WorkflowStepRequest(operation="boolean_cut", parameters=parameters, **overrides)


def test_workflow_counters_distinguish_geometry_and_execution_failures(tmp_path: Path) -> None:
    geometry_runner = _make_runner(
        {"boolean_cut": _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")}
    )
    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(operation="create_box", parameters={"length": 10}),
            _boolean_cut_request(),
            WorkflowStepRequest(operation="recompute", parameters={}),
        ],
        workspace=str(tmp_path),
        op_runner=geometry_runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.completed_steps == 1
    assert result.executed_steps == 2
    assert result.skipped_steps == 1
    assert result.operation_failures == 1
    assert result.geometry_failures == 1
    assert result.execution_failures == 0
    assert result.recovered_steps == 0
    assert result.warning_steps == 0
    assert result.no_effect_steps == 0

    failed_step = result.steps[1]
    assert failed_step.status == "failed"
    assert failed_step.failure_kind == "geometry"
    assert failed_step.error is not None
    assert failed_step.error["failure_kind"] == "geometry"
    assert failed_step.error["operation_succeeded"] is False
    assert failed_step.error["error_code"] == "BOOLEAN_NO_EFFECT"
    assert result.steps[2].status == "skipped"
    assert result.steps[2].failure_kind is None

    execution_runner = _make_runner(
        {
            "create_box": {
                "ok": False,
                "op": "create_box",
                "error": {"message": "boom", "error_type": "RuntimeError"},
            }
        }
    )
    execution_result = execute_workflow(
        document_id="doc1",
        steps=[WorkflowStepRequest(operation="create_box", parameters={"length": 10})],
        workspace=str(tmp_path),
        op_runner=execution_runner,
    )

    assert execution_result.ok is False
    assert execution_result.steps[0].failure_kind == "execution"
    assert execution_result.operation_failures == 1
    assert execution_result.execution_failures == 1
    assert execution_result.geometry_failures == 0


def test_workflow_counts_warning_and_no_effect_steps(tmp_path: Path) -> None:
    runner = _make_runner(
        {
            "boolean_fuse": {
                "ok": True,
                "op": "boolean_fuse",
                "result": {
                    "volume": 100.0,
                    "geometry": {"volume": 100.0, "solid_count": 2, "shape_type": "Compound"},
                    "warnings": [
                        "boolean_fuse produced no effective volume change (volume delta 0)",
                        "boolean_fuse produced 2 solids; single-solid result was not required",
                    ],
                },
            },
            "create_box": {"ok": True, "op": "create_box", "result": {"name": "Box1"}},
        }
    )
    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="boolean_fuse",
                parameters={"base_object": "Box1", "tool_object": "Tool1"},
            ),
            WorkflowStepRequest(operation="create_box", parameters={"length": 10}),
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is True and result.status == "completed"
    assert result.completed_steps == 2
    assert result.executed_steps == 2
    assert result.operation_failures == 0
    assert result.warning_steps == 1
    assert result.no_effect_steps == 1
    assert result.steps[0].failure_kind is None
    assert result.steps[0].geometry is not None
    assert "no effective volume change" in " ".join(result.steps[0].geometry["warnings"])
    assert result.steps[1].geometry is None


def test_workflow_recovers_strict_geometry_failure_without_retry_or_persisted_operation(
    tmp_path: Path,
) -> None:
    """No automatic retry and no persisted rejected operation.

    The fake runner is metadata-inert: its save/snapshot/restore responses are
    canned and do not write workspace files, so the revision assertion only
    proves the workflow did not persist the rejected operation beyond the
    explicit pre-step save. Real save/restore revision increments are covered
    by the workspace persistence test below.
    """
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []
    runner = _make_runner(
        {"boolean_cut": _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")},
        call_log=call_log,
        restored_revision=7,
    )

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="boolean_cut",
                parameters={
                    "base_object": "Box1",
                    "tool_object": "Tool1",
                    "validation_mode": "strict",
                },
                recover_on_failure=True,
                recovery_action="continue",
            ),
            WorkflowStepRequest(operation="recompute", parameters={}),
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False  # recovered, but not every step completed
    assert result.status == "recovered"
    assert result.steps[0].status == "recovered"
    assert result.steps[0].failure_kind == "geometry"
    assert result.steps[0].error is not None
    assert result.steps[0].error["failure_kind"] == "geometry"
    assert result.steps[0].error["operation_succeeded"] is False
    assert result.steps[1].status == "completed"

    assert result.completed_steps == 1
    assert result.executed_steps == 2
    assert result.skipped_steps == 0
    assert result.recovered_steps == 1
    assert result.operation_failures == 1
    assert result.geometry_failures == 1
    assert result.execution_failures == 0
    assert result.warning_steps == 0
    assert result.no_effect_steps == 0

    boolean_calls = [params for op, params in call_log if op == "boolean_cut"]
    assert len(boolean_calls) == 1  # no automatic retry
    assert boolean_calls[0]["validation_mode"] == "strict"

    restore_calls = [params for op, params in call_log if op == "restore_snapshot"]
    assert len(restore_calls) == 1
    assert restore_calls[0]["revision"] == 7

    save_calls = [op for op, _ in call_log if op == "save_document"]
    assert save_calls == ["save_document"]  # only the pre-step save, before the failure
    assert _read_revision(tmp_path, "doc1") == 7  # metadata-inert fake: no writes
    assert result.steps[0].recovery["preservation_snapshot_revision"] == 8  # metadata-inert fake: no writes


def test_workflow_recovery_persists_through_real_workspace_snapshot_and_restore(tmp_path: Path) -> None:
    """Exercise real workspace persistence: pre-step save 7->8, restore 8->9.

    The rejected boolean operation is never saved, so the on-disk artifact
    remains the pre-step save. Revision changes are attributable to the explicit
    pre-step save and to restore_snapshot's defined restore increment, not to
    the rejected operation.
    """
    _write_real_document(tmp_path, "doc1", 7, "initial")
    runner = _real_workspace_runner(tmp_path, "doc1")

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "recovered"
    step = result.steps[0]
    assert step.status == "recovered"
    assert step.failure_kind == "geometry"
    assert step.recovery is not None
    assert step.recovery["restoration_ok"] is True
    assert step.recovery["validation_ok"] is True
    assert step.recovery["target_revision"] == 8

    # The rejected operation performed no save after the pre-step save; the
    # restored artifact is the persisted pre-operation state. The only revision
    # change beyond the explicit pre-step save is restore_snapshot's +1. The
    # pre-step save here is simulated with a real file write (production save
    # additionally makes a best-effort r7 snapshot, outside this test's scope).
    assert _read_revision(tmp_path, "doc1") == 9
    assert step.recovery["preservation_snapshot_revision"] == 8
    restored_meta = ws_mod.read_meta(ws_mod.Workspace(root=tmp_path).meta_path("doc1"))
    assert restored_meta.get("restored_from_snapshot") is True
    assert restored_meta.get("restored_from_revision") == 8
    assert _read_document_bytes(tmp_path, "doc1") == b"saved-rev8"

    snapshots = {
        s["revision"]: s
        for s in ws_mod.list_snapshots(ws_mod.Workspace(root=tmp_path), "doc1")
    }
    # The pre-step snapshot (r8) and the restore's preservation snapshot (r8,
    # reused because the rejected operation was never persisted) both hold the
    # saved state; the current document is restored from r8 at revision 9.
    assert 8 in snapshots
    assert (tmp_path / "snapshots" / "doc1.r8.fcstd").read_bytes() == b"saved-rev8"


def test_workflow_fails_closed_when_snapshot_has_no_revision(tmp_path: Path) -> None:
    """A successful snapshot response without a revision must not execute the step."""
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        call_log.append((op, dict(params)))
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 8}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {}}
        if op == "boolean_cut":
            return {"ok": True, "op": op, "result": {"done": True}}
        if op == "list_objects":
            return {"document_id": params["document_id"], "objects": [], "meta": {}}
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": []}
        if op == "validate":
            return {"document_id": params["document_id"], "all_valid": True, "objects": []}
        return {"ok": True, "op": op, "result": {"done": op}}

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "pre_step"
    assert step.error is not None
    assert step.error["error_type"] == "PreStepSnapshotFailed"
    assert step.recovery is not None and step.recovery["attempted"] is False
    ops = [op for op, _ in call_log]
    assert ops[:2] == ["save_document", "create_snapshot"]
    assert "boolean_cut" not in ops  # fail closed before executing
    assert "restore_snapshot" not in ops
    assert _read_revision(tmp_path, "doc1") == 7  # metadata-inert fake


def test_workflow_fails_closed_when_snapshot_revision_is_negative(tmp_path: Path) -> None:
    """A negative snapshot revision must fail closed before executing the step."""
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        call_log.append((op, dict(params)))
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 8}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {"revision": -1}}
        if op == "boolean_cut":
            return _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")
        if op == "list_objects":
            return {"document_id": params["document_id"], "objects": [], "meta": {}}
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": []}
        if op == "validate":
            return {"document_id": params["document_id"], "all_valid": True, "objects": []}
        return {"ok": True, "op": op, "result": {"done": op}}

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "pre_step"
    assert step.error is not None
    assert step.error["error_type"] == "PreStepSnapshotFailed"
    assert "negative revision" in str(step.error["message"])
    assert step.recovery is not None and step.recovery["attempted"] is False
    ops = [op for op, _ in call_log]
    assert ops[:2] == ["save_document", "create_snapshot"]
    assert "boolean_cut" not in ops  # fail closed before executing
    assert "restore_snapshot" not in ops
    assert _read_revision(tmp_path, "doc1") == 7  # metadata-inert fake


def test_workflow_accepts_zero_snapshot_revision(tmp_path: Path) -> None:
    """Zero is a valid non-negative snapshot revision; recovery behavior preserved."""
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        call_log.append((op, dict(params)))
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 8}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {"revision": 0}}
        if op == "boolean_cut":
            return _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")
        if op == "list_objects":
            return {"document_id": params["document_id"], "objects": [], "meta": {}}
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": []}
        if op == "validate":
            return {"document_id": params["document_id"], "all_valid": True, "objects": []}
        return {"ok": True, "op": op, "result": {"done": op}}

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    # A non-negative revision (including zero) proceeds to execute and fails as
    # geometry, preserving prior valid-revision behavior.
    assert result.ok is False and result.status == "recovered"
    step = result.steps[0]
    assert step.status == "recovered"
    assert step.failure_kind == "geometry"
    assert step.error is not None
    assert step.error["error_code"] == "BOOLEAN_NO_EFFECT"
    ops = [op for op, _ in call_log]
    assert ops[:3] == ["save_document", "create_snapshot", "boolean_cut"]
    assert "restore_snapshot" in ops  # recovery attempted against revision 0


def test_workflow_fails_closed_when_snapshot_revision_is_integral_float(tmp_path: Path) -> None:
    """An integral float revision (e.g. 1.0) is not a valid int and must fail closed."""
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        call_log.append((op, dict(params)))
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 8}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {"revision": 1.0}}
        if op == "boolean_cut":
            return _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")
        if op == "list_objects":
            return {"document_id": params["document_id"], "objects": [], "meta": {}}
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": []}
        if op == "validate":
            return {"document_id": params["document_id"], "all_valid": True, "objects": []}
        return {"ok": True, "op": op, "result": {"done": op}}

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "pre_step"
    assert step.error is not None
    assert step.error["error_type"] == "PreStepSnapshotFailed"
    assert step.recovery is not None and step.recovery["attempted"] is False
    ops = [op for op, _ in call_log]
    assert ops[:2] == ["save_document", "create_snapshot"]
    assert "boolean_cut" not in ops  # fail closed before executing
    assert "restore_snapshot" not in ops
    assert _read_revision(tmp_path, "doc1") == 7  # metadata-inert fake


def test_workflow_fails_closed_when_snapshot_revision_is_zero_float(tmp_path: Path) -> None:
    """A zero float revision (0.0) is not a valid int and must fail closed."""
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        call_log.append((op, dict(params)))
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 8}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {"revision": 0.0}}
        if op == "boolean_cut":
            return _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")
        if op == "list_objects":
            return {"document_id": params["document_id"], "objects": [], "meta": {}}
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": []}
        if op == "validate":
            return {"document_id": params["document_id"], "all_valid": True, "objects": []}
        return {"ok": True, "op": op, "result": {"done": op}}

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "pre_step"
    assert step.error is not None
    assert step.error["error_type"] == "PreStepSnapshotFailed"
    assert step.recovery is not None and step.recovery["attempted"] is False
    ops = [op for op, _ in call_log]
    assert ops[:2] == ["save_document", "create_snapshot"]
    assert "boolean_cut" not in ops  # fail closed before executing
    assert "restore_snapshot" not in ops
    assert _read_revision(tmp_path, "doc1") == 7  # metadata-inert fake


def test_workflow_failed_operation_without_recovery_leaves_real_workspace_untouched(tmp_path: Path) -> None:
    """Without recovery, a rejected operation persists nothing and advances no revision."""
    _write_real_document(tmp_path, "doc1", 7, "initial")
    call_log: list[tuple[str, dict[str, Any]]] = []
    runner = _real_workspace_runner(tmp_path, "doc1", call_log=call_log)

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request()],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.steps[0].failure_kind == "geometry"
    assert [op for op, _ in call_log] == ["boolean_cut"]  # no save/snapshot/restore
    assert _read_revision(tmp_path, "doc1") == 7
    assert _read_document_bytes(tmp_path, "doc1") == b"initial"
    assert ws_mod.list_snapshots(ws_mod.Workspace(root=tmp_path), "doc1") == []


def test_workflow_does_not_persist_failed_operation_without_recovery(tmp_path: Path) -> None:
    _write_meta(tmp_path, "doc1", 7)
    call_log: list[tuple[str, dict[str, Any]]] = []
    runner = _make_runner(
        {"boolean_cut": _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")},
        call_log=call_log,
    )

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request()],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.steps[0].failure_kind == "geometry"
    assert result.operation_failures == 1
    assert result.geometry_failures == 1
    assert result.execution_failures == 0
    assert [op for op, _ in call_log] == ["boolean_cut"]  # no save/snapshot/restore
    assert _read_revision(tmp_path, "doc1") == 7


def test_workflow_preserves_original_failure_kind_when_recovery_fails(tmp_path: Path) -> None:
    call_log: list[tuple[str, dict[str, Any]]] = []
    runner = _make_runner(
        {"boolean_cut": _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")},
        call_log=call_log,
        restore_ok=False,
    )

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.steps[0].status == "failed"
    assert result.steps[0].failure_kind == "geometry"
    assert result.steps[0].error is not None
    assert result.steps[0].error["recovery_failed"] is True
    assert result.steps[0].error["original_failure_kind"] == "geometry"
    assert result.steps[0].recovery is not None
    assert result.steps[0].recovery["restoration_ok"] is False
    assert result.recovered_steps == 0
    assert result.operation_failures == 1
    assert result.geometry_failures == 1
    assert result.execution_failures == 0
    assert result.executed_steps == 1


def test_workflow_classifies_post_step_check_failures_separately(tmp_path: Path) -> None:
    runner = _make_runner(
        {"create_box": {"ok": True, "op": "create_box", "result": {"name": "Box1"}}},
        validate_all_valid=False,
    )
    result = execute_workflow(
        document_id="doc1",
        steps=[WorkflowStepRequest(operation="create_box", parameters={"length": 10}, validate_after=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.steps[0].status == "failed"
    assert result.steps[0].failure_kind == "validation"
    assert result.steps[0].error is not None
    assert result.steps[0].error["operation_succeeded"] is True
    assert result.steps[0].error["validation_failed"] is True
    assert result.completed_steps == 0
    assert result.executed_steps == 1
    assert result.operation_failures == 0
    assert result.execution_failures == 0
    assert result.geometry_failures == 0


def test_workflow_counters_are_zero_for_plain_successful_workflow(tmp_path: Path) -> None:
    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(operation="create_document", parameters={}),
            WorkflowStepRequest(operation="create_box", parameters={"length": 10}),
        ],
        workspace=str(tmp_path),
        op_runner=_make_runner(),
    )

    assert result.ok is True and result.status == "completed"
    assert result.completed_steps == 2
    assert result.executed_steps == 2
    assert result.skipped_steps == 0
    assert result.recovered_steps == 0
    assert result.operation_failures == 0
    assert result.execution_failures == 0
    assert result.geometry_failures == 0
    assert result.warning_steps == 0
    assert result.no_effect_steps == 0


def _raising_runner(
    failing_ops: set[str], *, restored_revision: int = 7
) -> Any:
    """Runner that raises FreeCadOperationError for selected operations."""

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op in failing_ops:
            raise FreeCadOperationError(
                f"{op} failed",
                error_type="PreStepFailed",
                error_code="PRE_STEP_FAILED",
            )
        if op == "save_document":
            return {"ok": True, "op": op, "result": {"revision": 7}}
        if op == "create_snapshot":
            return {"ok": True, "op": op, "result": {"revision": 7}}
        if op == "restore_snapshot":
            return {
                "ok": True,
                "op": op,
                "result": {
                    "restored_revision": restored_revision,
                    "preservation_snapshot": {"revision": 8},
                },
            }
        if op == "list_objects":
            return {
                "document_id": params["document_id"],
                "objects": [{"name": "Box", "type": "Part::Box"}],
                "meta": {},
            }
        if op == "get_document_hierarchy":
            return {"document_id": params["document_id"], "hierarchy": [{"name": "Box"}]}
        if op == "validate":
            return {"document_id": params["document_id"], "all_valid": True, "objects": []}
        return {"ok": True, "op": op, "result": {"done": op}}

    return runner


def test_workflow_preserves_structured_error_code_from_raised_exception(tmp_path: Path) -> None:
    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "boolean_cut":
            raise FreeCadOperationError(
                "boolean_cut removed no material",
                error_type="BOOLEAN_NO_EFFECT",
                error_code="BOOLEAN_NO_EFFECT",
            )
        return _make_runner()(op, params)

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request()],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.executed_steps == 1
    assert result.operation_failures == 1
    assert result.geometry_failures == 1
    assert result.execution_failures == 0
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "geometry"
    assert step.error is not None
    assert step.error["error_code"] == "BOOLEAN_NO_EFFECT"
    assert step.error["failure_kind"] == "geometry"
    assert step.error["operation_succeeded"] is False


def test_workflow_captures_pre_step_save_exception(tmp_path: Path) -> None:
    _write_meta(tmp_path, "doc1", 7)
    runner = _raising_runner({"save_document"})

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    assert result.executed_steps == 1
    assert result.operation_failures == 0
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "pre_step"
    assert step.error is not None
    assert step.error["pre_step"] is True
    assert step.error["error_type"] == "PreStepSaveFailed"
    assert step.error["error_code"] == "PRE_STEP_FAILED"
    assert step.recovery is not None
    assert step.recovery["attempted"] is False
    assert _read_revision(tmp_path, "doc1") == 7


def test_workflow_captures_pre_step_snapshot_exception(tmp_path: Path) -> None:
    _write_meta(tmp_path, "doc1", 7)
    runner = _raising_runner({"create_snapshot"})

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "pre_step"
    assert step.error is not None
    assert step.error["error_type"] == "PreStepSnapshotFailed"
    assert step.error["error_code"] == "PRE_STEP_FAILED"
    assert step.recovery is not None
    assert step.recovery["attempted"] is False


def test_workflow_captures_restore_exception_without_crashing(tmp_path: Path) -> None:
    _write_meta(tmp_path, "doc1", 7)

    def runner(op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "restore_snapshot":
            raise FreeCadOperationError(
                "restore snapshot vanished",
                error_type="RestoreFailed",
                error_code="RESTORE_FAILED",
            )
        return _make_runner(
            {"boolean_cut": _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")}
        )(op, params)

    result = execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request(recover_on_failure=True)],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "geometry"
    assert step.error is not None
    assert step.error["error_code"] == "BOOLEAN_NO_EFFECT"
    assert step.error["recovery_failed"] is True
    assert step.recovery is not None
    assert step.recovery["restoration_ok"] is False
    assert step.recovery["original_error_code"] == "BOOLEAN_NO_EFFECT"
    assert result.operation_failures == 1
    assert result.geometry_failures == 1
    assert result.execution_failures == 0


def test_workflow_recovery_stop_counts_all_remaining_skipped_steps(tmp_path: Path) -> None:
    _write_meta(tmp_path, "doc1", 7)
    runner = _make_runner(
        {"boolean_cut": _geometry_failure("BOOLEAN_NO_EFFECT", "boolean_cut removed no material")},
        restored_revision=7,
    )

    result = execute_workflow(
        document_id="doc1",
        steps=[
            _boolean_cut_request(recover_on_failure=True, recovery_action="stop"),
            WorkflowStepRequest(operation="recompute", parameters={}),
            WorkflowStepRequest(operation="create_box", parameters={"length": 10}),
            WorkflowStepRequest(operation="recompute", parameters={}),
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "recovered"
    assert [s.status for s in result.steps] == ["recovered", "skipped", "skipped", "skipped"]
    assert [s.step_index for s in result.steps] == [0, 1, 2, 3]
    assert result.executed_steps == 1
    assert result.skipped_steps == 3
    assert result.recovered_steps == 1
    assert result.completed_steps == 0


def test_workflow_counts_geometry_findings_on_failed_post_check_step(tmp_path: Path) -> None:
    runner = _make_runner(
        {
            "create_box": {
                "ok": True,
                "op": "create_box",
                "result": {
                    "name": "Box1",
                    "warnings": ["boolean_fuse produced no effective volume change (volume delta 0)"],
                },
            }
        },
        validate_all_valid=False,
    )

    result = execute_workflow(
        document_id="doc1",
        steps=[
            WorkflowStepRequest(
                operation="create_box",
                parameters={"length": 10},
                validate_after=True,
            )
        ],
        workspace=str(tmp_path),
        op_runner=runner,
    )

    assert result.ok is False and result.status == "failed"
    step = result.steps[0]
    assert step.status == "failed"
    assert step.failure_kind == "validation"
    assert step.error is not None and step.error["operation_succeeded"] is True
    # The no-effect finding is reported on the operation result, so counters
    # include it even though the step later failed its post-step validation.
    assert result.no_effect_steps == 1
    assert result.warning_steps == 1
    assert result.operation_failures == 0
    assert result.geometry_failures == 0


def test_is_geometry_error_requires_explicit_geometry_code() -> None:
    """Classification is strict: explicit codes win, no loose type/substring matching."""
    assert _is_geometry_error({"error_code": "BOOLEAN_NO_EFFECT"}) is True
    assert _is_geometry_error({"error_type": "BOOLEAN_NO_EFFECT"}) is True
    assert _is_geometry_error({"message": "BOOLEAN_NO_EFFECT: no material"}) is True

    # An explicit non-geometry code is authoritative even when the rest looks geometric.
    assert _is_geometry_error({"error_code": "EXECUTION_TIMEOUT"}) is False
    assert _is_geometry_error({"error_code": "EXECUTION_TIMEOUT", "error_type": "BOOLEAN_NO_EFFECT"}) is False

    # Execution-only error types must not be misclassified by substring matching.
    assert _is_geometry_error({"error_type": "BOOLEAN_EXECUTION_FAILED"}) is False
    assert _is_geometry_error({"error_type": "BOOLEAN_EXECUTION_FAILED", "message": "boolean_cut failed"}) is False

    # Loose message substring without token boundaries is not a geometry code.
    assert _is_geometry_error({"message": "XBOOLEAN_NO_EFFECTY"}) is False
    assert _is_geometry_error({"message": "BOOLEAN_EXECUTION_FAILED"}) is False

    assert _is_geometry_error(None) is False
    assert _is_geometry_error("BOOLEAN_NO_EFFECT") is False
    assert _is_geometry_error({}) is False


def _raw_envelope_failure(nested_code: Any, top_code: str) -> dict[str, Any]:
    return {
        "ok": False,
        "op": "boolean_cut",
        "error": {
            "message": "boolean_cut removed no material",
            "error_type": "BooleanHandler",
            "error_code": nested_code,
        },
        "error_code": top_code,
    }


def _run_raw_envelope_failure(payload: dict[str, Any], tmp_path: Path) -> Any:
    _write_meta(tmp_path, "doc1", 7)
    runner = _make_runner({"boolean_cut": payload})
    return execute_workflow(
        document_id="doc1",
        steps=[_boolean_cut_request()],
        workspace=str(tmp_path),
        op_runner=runner,
    )


def test_workflow_uses_top_level_error_code_when_nested_code_is_null(tmp_path: Path) -> None:
    result = _run_raw_envelope_failure(_raw_envelope_failure(None, "BOOLEAN_NO_EFFECT"), tmp_path)
    step = result.steps[0]
    assert step.failure_kind == "geometry"
    assert step.error is not None
    assert step.error["error_code"] == "BOOLEAN_NO_EFFECT"


def test_workflow_uses_top_level_error_code_when_nested_code_is_numeric(tmp_path: Path) -> None:
    result = _run_raw_envelope_failure(_raw_envelope_failure(123, "BOOLEAN_NO_EFFECT"), tmp_path)
    step = result.steps[0]
    assert step.failure_kind == "geometry"
    assert step.error["error_code"] == "BOOLEAN_NO_EFFECT"


def test_workflow_prefers_nested_valid_error_code_over_top_level(tmp_path: Path) -> None:
    result = _run_raw_envelope_failure(
        _raw_envelope_failure("BOOLEAN_EMPTY_RESULT", "BOOLEAN_NO_EFFECT"), tmp_path
    )
    step = result.steps[0]
    assert step.failure_kind == "geometry"
    assert step.error["error_code"] == "BOOLEAN_EMPTY_RESULT"


def test_workflow_non_geometry_top_level_code_is_execution(tmp_path: Path) -> None:
    result = _run_raw_envelope_failure(_raw_envelope_failure(None, "EXECUTION_TIMEOUT"), tmp_path)
    step = result.steps[0]
    assert step.failure_kind == "execution"
    assert step.error is not None
    assert step.error["error_code"] == "EXECUTION_TIMEOUT"