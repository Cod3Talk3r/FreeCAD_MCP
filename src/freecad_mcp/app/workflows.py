"""Parent-side Method A workflow helpers for M19.

Provides concise model-state snapshots and normalized artifact/revision
references (P2) and deterministic multi-step workflow execution (P3)
by reusing existing bridge operations and workspace metadata.
This module must remain FreeCAD-free (no FreeCAD/Part/FreeCADGui imports).
"""

import os
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from freecad_mcp.freecad_bridge import workspace as ws_mod
from freecad_mcp.freecad_bridge.errors import resolve_error_code
from freecad_mcp.freecad_bridge.runner import OPERATIONS

from .workflow_contracts import (
    DocumentArtifactRef,
    ModelStateReference,
    ModelStateSnapshot,
    ModelStateSummary,
    ObjectStateSummary,
    WorkflowFailureKind,
    WorkflowResult,
    WorkflowStepRequest,
    WorkflowStepResult,
)

def _result_ok(result: Any) -> bool:
    """Return True when a bridge result genuinely indicates success.

    Supports both legacy envelopes (``{"ok": True, ...}``) and the unwrapped
    payloads returned by ``DirectBackend`` (no top-level ``ok``).  A result that
    explicitly carries ``ok=False`` or an ``error`` key is never treated as
    successful.
    """
    if not isinstance(result, Mapping):
        return False
    if "ok" in result:
        return bool(result.get("ok"))
    return "error" not in result


#: Runner error codes that indicate a geometric postcondition rejection rather
#: than an execution failure.  They are used to classify workflow step failures
#: and to separate execution failures from geometry failures in counters.
_GEOMETRY_ERROR_CODES = frozenset(
    {
        "BOOLEAN_NO_EFFECT",
        "BOOLEAN_INVALID_RESULT",
        "BOOLEAN_UNEXPECTED_VOLUME",
        "BOOLEAN_UNEXPECTED_SOLID_COUNT",
        "BOOLEAN_EMPTY_RESULT",
        "GEOMETRIC_POSTCONDITION_FAILED",
    }
)


def _error_code(error: Mapping[str, Any] | None) -> str | None:
    """Return an error code from a structured error payload, if present."""
    if not isinstance(error, Mapping):
        return None
    code = error.get("error_code")
    return code if isinstance(code, str) else None


def _is_geometry_error(error: Mapping[str, Any] | None) -> bool:
    """Return True when a structured error denotes a geometric postcondition failure.

    Classification is strict: an explicit ``error_code`` is authoritative
    (geometry only when it is one of :data:`_GEOMETRY_ERROR_CODES`). When no
    code is present, ``error_type`` must exactly equal a known geometry code,
    or the message must contain a known geometry code as a standalone token.

    Loose ``BOOLEAN_``/``GEOMETRIC`` substring matching is intentionally not
    used so execution-only errors such as ``BOOLEAN_EXECUTION_FAILED`` are
    classified as execution failures instead of geometry failures.
    """
    if not isinstance(error, Mapping):
        return False
    code = _error_code(error)
    if code is not None:
        return code in _GEOMETRY_ERROR_CODES
    error_type = error.get("error_type")
    if isinstance(error_type, str) and error_type in _GEOMETRY_ERROR_CODES:
        return True
    message = error.get("message")
    if isinstance(message, str) and any(
        re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", message)
        for token in _GEOMETRY_ERROR_CODES
    ):
        return True
    return False


def _extract_geometry_payload(
    op_result: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Extract normalized geometry information/warnings from an operation result."""
    if not isinstance(op_result, Mapping):
        return None
    payload = op_result.get("result")
    if not isinstance(payload, Mapping):
        payload = op_result
    if not isinstance(payload, Mapping):
        return None

    geometry = payload.get("geometry")
    geometry = dict(geometry) if isinstance(geometry, Mapping) else {}

    warnings = payload.get("warnings")
    if isinstance(warnings, list) and warnings:
        geometry["warnings"] = list(warnings)

    # Also surface the scalar result fields directly for non-Boolean or older
    # envelopes that do not nest them under "geometry".
    for key in (
        "volume",
        "volume_delta_abs",
        "volume_delta_pct",
        "shape_type",
        "solid_count",
        "face_count",
        "edge_count",
        "is_valid",
        "is_null",
        "bounding_box",
    ):
        if key in payload and key not in geometry:
            geometry[key] = payload[key]

    return geometry or None


def _geometry_warnings(geometry: Mapping[str, Any] | None) -> list[str]:
    """Return string warnings from an extracted geometry payload."""
    if not geometry:
        return []
    warnings = geometry.get("warnings")
    return [str(w) for w in warnings] if isinstance(warnings, list) else []


def _has_no_effect_warning(geometry: Mapping[str, Any] | None) -> bool:
    """Return True when the geometry payload reports no effective volume change."""
    return any("no effective volume change" in w.lower() for w in _geometry_warnings(geometry))


def _has_geometry_warnings(geometry: Mapping[str, Any] | None) -> bool:
    """Return True when the geometry payload includes any warnings."""
    return bool(_geometry_warnings(geometry))


def _classify_operation_failure(
    error: Mapping[str, Any] | None,
) -> WorkflowFailureKind:
    """Classify an operation error as 'geometry' or 'execution'."""
    return "geometry" if _is_geometry_error(error) else "execution"


def _error_with_flags(
    error: Mapping[str, Any] | None, **flags: Any
) -> dict[str, Any] | None:
    """Return a copy of a structured error with additional classification flags."""
    base: dict[str, Any] = dict(error) if isinstance(error, Mapping) else {}
    if not base:
        base = {"message": "operation failed", "error_type": "OperationFailed"}
    base.update(flags)
    return base


def _exception_to_error(exc: BaseException) -> dict[str, Any]:
    """Build a structured error dict from an exception raised by the runner.

    Preserves structured FreeCAD bridge error metadata (``error_type``,
    ``error_code``, ``stage``, ``request_id`` and ``details``) so workflow
    failure classification and counters are not degraded to a bare exception
    message when the production execution path raises instead of returning an
    ``ok=False`` envelope.
    """
    error: dict[str, Any] = {"message": str(exc)}
    error_type = getattr(exc, "error_type", None)
    if isinstance(error_type, str) and error_type:
        error["error_type"] = error_type
    else:
        error["error_type"] = type(exc).__name__
    for attr in ("error_code", "stage", "request_id"):
        value = getattr(exc, attr, None)
        if value is not None:
            error[attr] = value
    details = getattr(exc, "details", None)
    if details is not None:
        error["details"] = details
    return error


def _failure_error_payload(op_result: Mapping[str, Any]) -> dict[str, Any]:
    """Return a structured error payload for an ``ok=False`` operation result.

    Merges a top-level ``error_code`` (some operations place it beside ``error``
    rather than inside it) and normalizes non-mapping error values so workflow
    classification always sees a consistent error shape.
    """
    raw_error = op_result.get("error")
    # Mirror the production adapters: a nested code wins when it is a string,
    # otherwise a valid top-level envelope code is used. Non-string nested
    # codes (e.g. null/numeric metadata) must not block the fallback.
    error_code = resolve_error_code(raw_error, op_result)
    if isinstance(raw_error, Mapping):
        error = dict(raw_error)
        if error_code is not None:
            error["error_code"] = error_code
        return error
    error: dict[str, Any] = {
        "message": str(raw_error) if raw_error is not None else "operation failed",
        "error_type": "OperationFailed",
    }
    if error_code is not None:
        error["error_code"] = error_code
    return error


def _skipped_step_result(
    step: WorkflowStepRequest, index: int, reason: str
) -> WorkflowStepResult:
    """Build the standard skipped-step result for *step* at *index*."""
    return WorkflowStepResult(
        step_index=index,
        operation=step.operation,
        label=step.label,
        status="skipped",
        ok=False,
        result=None,
        error={"message": reason, "error_type": "SkippedStep"},
        inspection=None,
        validation=None,
        artifact_ref=None,
        state_ref=None,
        recovery=None,
        failure_kind=None,
        geometry=None,
    )


def _pre_step_failure(
    step: WorkflowStepRequest,
    index: int,
    *,
    message: str,
    error_type: str,
    cause: Mapping[str, Any] | None = None,
) -> WorkflowStepResult:
    """Build a failed step result for a pre-step save/snapshot failure."""
    error: dict[str, Any] = {
        "message": message,
        "error_type": error_type,
        "pre_step": True,
        "failure_kind": "pre_step",
    }
    if isinstance(cause, Mapping):
        if cause.get("error_code") is not None:
            error["error_code"] = cause["error_code"]
        if cause.get("error_type") is not None:
            error["underlying_error_type"] = cause["error_type"]
    return WorkflowStepResult(
        step_index=index,
        operation=step.operation,
        label=step.label,
        status="failed",
        ok=False,
        result=None,
        error=error,
        recovery={
            "attempted": False,
            "target_revision": None,
            "restoration_ok": False,
            "validation_ok": False,
            "preservation_snapshot_revision": None,
            "error": message,
        },
        failure_kind="pre_step",
        geometry=None,
    )


#: Maximum number of per-object summaries included in a snapshot.
MAX_SNAPSHOT_OBJECTS = 50

#: Operation names used for validate-after behavior (runner operation names).
_VALIDATE_OPS = {"validate"}

#: Operation-specific parameter defaults applied before forwarding to the
#: runner.  These mirror the MCP tool schema defaults so that the workflow
#: path behaves identically to direct tool calls when optional parameters
#: are omitted.  Only optional positional/dimensional parameters receive
#: defaults; required geometric parameters (radius, length, width, height,
#: vertices, etc.) must still be supplied by the caller.
OPERATION_DEFAULTS: dict[str, dict[str, Any]] = {
    "sketch_add_rectangle": {"x": 0.0, "y": 0.0},
    "sketch_add_circle": {"center_x": 0.0, "center_y": 0.0},
    "sketch_add_ellipse": {"center_x": 0.0, "center_y": 0.0},
    "sketch_add_regular_polygon": {
        "center_x": 0.0,
        "center_y": 0.0,
        "rotation_deg": 0.0,
    },
    "sketch_add_triangle": {
        "x1": 0.0,
        "y1": 0.0,
        "x2": 1.0,
        "y2": 0.0,
        "x3": 0.0,
        "y3": 1.0,
    },
    "sketch_edit_circle": {
        "center_x": 0.0,
        "center_y": 0.0,
        "radius": 5.0,
    },
    "sketch_edit_ellipse": {
        "center_x": 0.0,
        "center_y": 0.0,
        "major_radius": 5.0,
        "minor_radius": 3.0,
        "rotation_deg": 0.0,
    },
    "sketch_edit_rectangle": {
        "x": 0.0,
        "y": 0.0,
        "width": 5.0,
        "height": 3.0,
        "rotation_deg": 0.0,
    },
    "sketch_edit_line": {
        "start_x": 0.0,
        "start_y": 0.0,
        "end_x": 1.0,
        "end_y": 0.0,
    },
    "sketch_edit_regular_polygon": {
        "center_x": 0.0,
        "center_y": 0.0,
        "radius": 5.0,
        "sides": 5,
        "rotation_deg": 0.0,
    },
    "create_box": {
        "object_name": "Box1",
        "length": 10.0,
        "width": 5.0,
        "height": 3.0,
        "x": 0.0,
        "y": 0.0,
        "z": 0.0,
    },
    "create_cylinder": {
        "object_name": "Cyl1",
        "radius": 2.0,
        "height": 7.0,
        "x": 0.0,
        "y": 0.0,
        "z": 0.0,
    },
    "tank": {
        "object_name": "Tank1",
        "length": 20.0,
        "width": 15.0,
        "height": 10.0,
    },
}

OpRunner = Callable[[str, dict[str, Any]], Mapping[str, Any] | dict[str, Any]]


def _resolve_workspace(workspace: str | None) -> ws_mod.Workspace:
    if workspace:
        return ws_mod.Workspace(root=Path(os.path.normpath(workspace)).resolve())
    return ws_mod.Workspace.from_env()


def _normalized_document_id(document_id: str) -> str:
    return ws_mod.validate_document_id(document_id)


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def build_document_artifact_ref(
    document_id: str, *, workspace: str | None = None
) -> DocumentArtifactRef:
    """Build normalized artifact/revision references from workspace metadata/files."""
    normalized = _normalized_document_id(document_id)
    wks = _resolve_workspace(workspace)
    root = str(wks.root.resolve())

    fcstd_path = str(wks.document_path(normalized))
    meta_path = str(wks.meta_path(normalized))
    fcstd_exists = Path(fcstd_path).is_file()
    meta_exists = Path(meta_path).is_file()
    meta = ws_mod.read_meta(Path(meta_path)) if meta_exists else {}

    snapshots = ws_mod.list_snapshots(wks, normalized)
    snapshot_count = len(snapshots)
    latest_snapshot_revision = None
    latest_snapshot_path = None
    if snapshots:
        latest = snapshots[-1]
        latest_snapshot_revision = _to_int(latest.get("revision"))
        latest_snapshot_path = latest.get("snapshot_path")

    return DocumentArtifactRef(
        document_id=normalized,
        workspace_root=root,
        fcstd_path=fcstd_path,
        fcstd_exists=fcstd_exists,
        meta_path=meta_path,
        meta_exists=meta_exists,
        revision=_to_int(meta.get("revision")) if meta_exists else None,
        created_at=meta.get("created_at") if meta_exists else None,
        last_saved_at=meta.get("last_saved_at") if meta_exists else None,
        last_modified_at=meta.get("last_modified_at") if meta_exists else None,
        latest_snapshot_revision=latest_snapshot_revision,
        latest_snapshot_path=latest_snapshot_path,
        snapshot_count=snapshot_count,
    )


def _sorted_objects(raw_objects: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_objects, list):
        return []
    items = [obj for obj in raw_objects if isinstance(obj, dict)]
    return sorted(items, key=lambda obj: str(obj.get("name", "")))


def _validity_map(validate_result: dict[str, Any] | None) -> dict[str, bool]:
    if not validate_result:
        return {}
    raw = validate_result.get("objects")
    if not isinstance(raw, list):
        return {}
    out: dict[str, bool] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        valid = item.get("valid")
        if isinstance(name, str) and isinstance(valid, bool):
            out[name] = valid
    return out


def build_model_state_snapshot(
    document_id: str,
    *,
    workspace: str | None = None,
    op_runner: OpRunner,
) -> ModelStateSnapshot:
    """Collect a concise, bounded model-state snapshot using existing operations.

    ``op_runner(operation, parameters)`` must execute an allowlisted bridge/runner
    operation and return its payload dict (same shape as DirectBackend data).
    """
    normalized = _normalized_document_id(document_id)
    wks = _resolve_workspace(workspace)
    workspace_root = str(wks.root.resolve())
    collected_at = datetime.now(timezone.utc).isoformat()
    notes: list[str] = []

    common_params: dict[str, Any] = {"document_id": normalized, "workspace": workspace or ""}

    list_result: dict[str, Any] | None = None
    hierarchy_result: dict[str, Any] | None = None
    validate_result: dict[str, Any] | None = None

    try:
        raw = op_runner("list_objects", common_params)
        list_result = dict(raw) if isinstance(raw, Mapping) else None
    except Exception as exc:  # noqa: BLE001 - surface as unavailable info
        notes.append(f"list_objects unavailable: {type(exc).__name__}: {exc}")

    try:
        raw = op_runner("get_document_hierarchy", common_params)
        hierarchy_result = dict(raw) if isinstance(raw, Mapping) else None
    except Exception as exc:  # noqa: BLE001 - surface as unavailable info
        notes.append(f"get_document_hierarchy unavailable: {type(exc).__name__}: {exc}")

    try:
        raw = op_runner("validate", common_params)
        validate_result = dict(raw) if isinstance(raw, Mapping) else None
    except Exception as exc:  # noqa: BLE001 - surface as unavailable info
        notes.append(f"validate unavailable: {type(exc).__name__}: {exc}")

    # Build artifact ref after live inspection attempts so persisted metadata reflects
    # current workspace sidecar state (e.g. revision changes). This does not imply
    # unsaved in-memory changes were persisted.
    artifact_ref = build_document_artifact_ref(normalized, workspace=workspace)

    objects_raw = _sorted_objects(list_result.get("objects") if list_result else None)
    validity = _validity_map(validate_result)
    summaries: list[ObjectStateSummary] = []
    for obj in objects_raw[:MAX_SNAPSHOT_OBJECTS]:
        name = str(obj.get("name", ""))
        summaries.append(
            ObjectStateSummary(
                name=name,
                type=str(obj.get("type", "")),
                label=obj.get("label") if isinstance(obj.get("label"), str) else None,
                shape_type=obj.get("shape_type") if isinstance(obj.get("shape_type"), str) else None,
                volume=float(obj["volume"]) if isinstance(obj.get("volume"), (int, float)) and not isinstance(obj.get("volume"), bool) else None,
                valid=validity.get(name),
            )
        )

    truncated = len(objects_raw) > MAX_SNAPSHOT_OBJECTS
    if truncated:
        notes.append(
            f"object summaries truncated to {MAX_SNAPSHOT_OBJECTS} of {len(objects_raw)} objects"
        )

    hierarchy_available = isinstance(hierarchy_result, dict) and isinstance(
        hierarchy_result.get("hierarchy"), list
    )
    root_hierarchy_count = (
        len(hierarchy_result.get("hierarchy", [])) if hierarchy_available and hierarchy_result else 0
    )
    if not hierarchy_available:
        notes.append("ownership hierarchy unavailable")

    validation_available = isinstance(validate_result, dict) and "all_valid" in validate_result
    all_valid = (
        validate_result.get("all_valid")
        if validation_available and isinstance(validate_result.get("all_valid"), bool)
        else None
    )
    if not validation_available:
        notes.append("validation results unavailable")

    if list_result is None:
        notes.append("object listing unavailable")
        object_count = 0
    else:
        object_count = len(objects_raw)

    # Do not populate live snapshot revision from persisted sidecar or list_objects meta:
    # existing mechanisms cannot establish that the live in-memory snapshot corresponds
    # to an exact persisted revision (unsaved changes may exist).
    if artifact_ref.revision is not None or (
        list_result
        and isinstance(list_result.get("meta"), dict)
        and _to_int(list_result.get("meta", {}).get("revision")) is not None
    ):
        notes.append(
            "live snapshot revision not independently established from persisted metadata"
        )
    revision = None

    state_ref = ModelStateReference(
        document_id=normalized,
        workspace_root=workspace_root,
        revision=revision,
        freshness="live_inspection",
        collected_at=collected_at,
    )

    summary = ModelStateSummary(
        object_count=object_count,
        root_hierarchy_count=root_hierarchy_count,
        all_valid=all_valid,
        objects=summaries,
        hierarchy_available=hierarchy_available,
        validation_available=validation_available,
        truncated=truncated,
        notes=sorted(set(notes)),
    )

    return ModelStateSnapshot(
        document_id=normalized,
        workspace_root=workspace_root,
        state_ref=state_ref,
        artifact_ref=artifact_ref,
        summary=summary,
    )

def execute_workflow(
    *,
    document_id: str,
    steps: list[WorkflowStepRequest],
    workspace: str | None = None,
    op_runner: OpRunner,
) -> WorkflowResult:
    """Execute an ordered list of allowlisted operations sequentially (M19 P3/P4).

    Reuses ``op_runner`` (DirectBackend/bridge execution path) for operations and
    validation/inspection helpers. Stops on first step failure by default. Later
    steps are recorded as skipped and not executed.

    When a step has ``recover_on_failure=True``, the step first saves the document
    and creates a pre-step snapshot. If the operation then fails, including a
    strict geometric postcondition failure, that exact snapshot is restored and
    verified. Recovery only triggers for operation failures (not validation or
    inspection failures). A recovered step has ``status="recovered"`` and
    ``ok=True`` but is not counted in ``completed_steps``. The overall workflow
    status is ``"recovered"`` if at least one step was recovered and no later
    steps failed; otherwise ``"completed"`` if all steps completed, or
    ``"failed"`` if any step failed without recovery.

    Operation results may be delivered either as ``ok=False`` envelopes or as
    raised exceptions (the production ``DirectBackend`` path raises
    ``FreeCadOperationError``). Both are normalized into structured errors that
    preserve ``error_code``/``error_type``/``stage``/``request_id``/``details``,
    so geometry failures keep their structured codes through the workflow and
    through counters. Pre-step save/snapshot failures and restore failures are
    captured as step failures instead of propagating.

    Each step result includes ``failure_kind`` (``execution``, ``geometry``,
    ``validation``, ``inspection``, or ``pre_step``; ``"recovery"`` is reserved
    for workflow-internal recovery orchestration failures and is not currently
    produced) and, when the operation reports it, normalized ``geometry``
    information/warnings. The workflow result includes counters for
    executed/skipped/recovered steps and separates operation failures into
    execution and geometry failures, plus warning and no-effect step counts.
    Warning/no-effect counts are based on the operation's reported geometry and
    are applied to every executed step regardless of final status (completed,
    recovered, or failed), so they stay consistent across paths. Recovery
    restores the exact pre-step snapshot and never re-executes a step with
    modified parameters; with ``recovery_action="stop"`` all remaining steps
    are recorded as skipped (and counted) before the workflow ends.

    Revision/persistence invariant: a rejected operation itself never saves,
    recomputes, or writes workspace metadata, so without recovery the document
    revision is unchanged. With recovery, the explicit pre-step save and the
    existing ``restore_snapshot`` behavior (which preserves the current state
    and advances the revision by one, per its contract) are the only revision
    changes; they are attributable to recovery, not to the rejected operation.
    """
    try:
        normalized_doc = _normalized_document_id(document_id)
    except Exception as exc:  # noqa: BLE001
        return WorkflowResult(
            ok=False,
            status="failed",
            document_id=str(document_id),
            workspace_root=None,
            total_steps=len(steps),
            completed_steps=0,
            steps=[],
            error={"message": str(exc), "error_type": type(exc).__name__},
            artifact_ref=None,
        )

    wks = _resolve_workspace(workspace)
    workspace_root = str(wks.root.resolve())
    ws_arg = workspace or ""
    step_results: list[WorkflowStepResult] = []
    failed = False
    completed_steps = 0
    any_recovered = False
    actual_failure = False  # True if a step genuinely failed (not recovery stop)
    executed_steps = 0
    skipped_steps = 0
    recovered_steps = 0
    operation_failures = 0
    execution_failures = 0
    geometry_failures = 0
    warning_steps = 0
    no_effect_steps = 0

    for idx, step in enumerate(steps):
        if failed:
            step_results.append(
                _skipped_step_result(
                    step,
                    idx,
                    reason="skipped due to earlier workflow step failure",
                )
            )
            skipped_steps += 1
            continue

        executed_steps += 1

        # Build effective params with consistent workflow document/workspace context.
        params = dict(step.parameters or {})
        if "document_id" in params and params["document_id"] not in (None, "", normalized_doc):
            msg = (
                f"step parameter document_id {params['document_id']!r} conflicts with "
                f"workflow document_id {normalized_doc!r}"
            )
            step_results.append(
                WorkflowStepResult(
                    step_index=idx,
                    operation=step.operation,
                    label=step.label,
                    status="failed",
                    ok=False,
                    result=None,
                    error={
                        "message": msg,
                        "error_type": "ValueError",
                        "pre_step": True,
                        "failure_kind": "pre_step",
                    },
                    recovery=None,
                    failure_kind="pre_step",
                    geometry=None,
                )
            )
            failed = True
            actual_failure = True
            continue
        if "document_id" in params or step.operation in OPERATIONS:
            params.setdefault("document_id", normalized_doc)
        if "workspace" in params or step.operation in OPERATIONS:
            params.setdefault("workspace", ws_arg)

        # Apply operation-specific parameter defaults so the workflow path
        # behaves identically to direct tool calls when optional parameters
        # are omitted (FIX-01).
        op_defaults = OPERATION_DEFAULTS.get(step.operation)
        if op_defaults:
            for key, default_value in op_defaults.items():
                params.setdefault(key, default_value)

        if step.operation not in OPERATIONS:
            step_results.append(
                WorkflowStepResult(
                    step_index=idx,
                    operation=step.operation,
                    label=step.label,
                    status="failed",
                    ok=False,
                    result=None,
                    error={
                        "message": f"unknown or non-allowlisted operation: {step.operation!r}",
                        "error_type": "UnknownOperation",
                        "pre_step": True,
                        "failure_kind": "pre_step",
                    },
                    recovery=None,
                    failure_kind="pre_step",
                    geometry=None,
                )
            )
            failed = True
            actual_failure = True
            continue

        # Pre-step preparation for recovery-enabled steps.
        pre_step_snapshot_revision: int | None = None
        if step.recover_on_failure:
            # 1. Save the document to ensure current live state is persisted.
            save_error: dict[str, Any] | None = None
            try:
                save_result: Any = op_runner(
                    "save_document", {"document_id": normalized_doc, "workspace": ws_arg}
                )
            except Exception as exc:  # noqa: BLE001
                save_result = None
                save_error = _exception_to_error(exc)
            if not _result_ok(save_result):
                cause = save_error if isinstance(save_error, Mapping) else None
                message = "pre-step save failed"
                if cause is not None:
                    message = f"pre-step save failed: {cause.get('message', 'unknown error')}"
                step_results.append(
                    _pre_step_failure(
                        step,
                        idx,
                        message=message,
                        error_type="PreStepSaveFailed",
                        cause=cause,
                    )
                )
                failed = True
                actual_failure = True
                continue

            # 2. Create a snapshot at the new persisted revision.
            snapshot_error: dict[str, Any] | None = None
            try:
                snapshot_result: Any = op_runner(
                    "create_snapshot", {"document_id": normalized_doc, "workspace": ws_arg}
                )
            except Exception as exc:  # noqa: BLE001
                snapshot_result = None
                snapshot_error = _exception_to_error(exc)
            if not _result_ok(snapshot_result):
                cause = snapshot_error if isinstance(snapshot_error, Mapping) else None
                message = "pre-step snapshot failed"
                if cause is not None:
                    message = f"pre-step snapshot failed: {cause.get('message', 'unknown error')}"
                step_results.append(
                    _pre_step_failure(
                        step,
                        idx,
                        message=message,
                        error_type="PreStepSnapshotFailed",
                        cause=cause,
                    )
                )
                failed = True
                actual_failure = True
                continue

            # 3. Capture the exact revision from the snapshot creation response.
            snapshot_payload = (
                snapshot_result.get("result")
                if isinstance(snapshot_result, Mapping)
                else None
            )
            raw_revision: Any = None
            if isinstance(snapshot_payload, Mapping):
                raw_revision = snapshot_payload.get("revision")
            if raw_revision is None and isinstance(snapshot_result, Mapping):
                raw_revision = snapshot_result.get("revision")

            # Accept only a non-bool, non-negative integer revision. Float,
            # boolean, string, and other invalid types fail closed so a
            # mutating operation cannot execute without a restoration target
            # accepted by the restore runner.
            if isinstance(raw_revision, bool) or not isinstance(raw_revision, int):
                pre_step_snapshot_revision: int | None = None
            elif raw_revision < 0:
                pre_step_snapshot_revision = raw_revision
            else:
                pre_step_snapshot_revision = raw_revision

            if pre_step_snapshot_revision is None or pre_step_snapshot_revision < 0:
                # A successful snapshot without a usable (non-negative integer)
                # revision cannot provide the exact restoration target, so fail
                # closed instead of executing without recovery.
                if pre_step_snapshot_revision is None:
                    message = (
                        "pre-step snapshot failed: snapshot response did not "
                        "include a revision"
                    )
                else:
                    message = (
                        "pre-step snapshot failed: snapshot response reported a "
                        f"negative revision ({pre_step_snapshot_revision})"
                    )
                step_results.append(
                    _pre_step_failure(
                        step,
                        idx,
                        message=message,
                        error_type="PreStepSnapshotFailed",
                        cause=snapshot_result if isinstance(snapshot_result, Mapping) else None,
                    )
                )
                failed = True
                actual_failure = True
                continue

        # Execute operation via existing execution path.
        op_result: dict[str, Any] | None = None
        op_error: dict[str, Any] | None = None
        operation_succeeded = True  # Assume success unless exception or explicit ok=False
        try:
            raw = op_runner(step.operation, params)
            op_result = dict(raw) if isinstance(raw, Mapping) else {"value": raw}
            # Support both envelope format (with "ok" field) and direct result format.
            if "ok" in op_result:
                operation_succeeded = bool(op_result.get("ok"))
                if not operation_succeeded:
                    op_error = _failure_error_payload(op_result)
        except Exception as exc:  # noqa: BLE001
            operation_succeeded = False
            op_error = _exception_to_error(exc)
            op_result = None

        # Central warning/no-effect accounting for every step that actually
        # executed the operation (completed, recovered, or failed).  Counts are
        # based on the operation's reported geometry payload, independent of
        # the step's final status, so counters stay consistent across paths.
        step_geometry = _extract_geometry_payload(op_result)
        if _has_no_effect_warning(step_geometry):
            no_effect_steps += 1
        if _has_geometry_warnings(step_geometry):
            warning_steps += 1

        # Recovery path: only for operation failures when recover_on_failure is True.
        recovery_info: dict[str, Any] | None = None
        if not operation_succeeded and step.recover_on_failure and pre_step_snapshot_revision is not None:
            # Attempt recovery by restoring the pre-step snapshot.
            restore_error: dict[str, Any] | None = None
            try:
                restore_result: Any = op_runner(
                    "restore_snapshot",
                    {"document_id": normalized_doc, "revision": pre_step_snapshot_revision, "workspace": ws_arg},
                )
            except Exception as exc:  # noqa: BLE001
                restore_result = None
                restore_error = _exception_to_error(exc)
            restoration_ok = _result_ok(restore_result)
            validation_ok = False
            preservation_rev = None
            recovery_error: str | None = None

            if restoration_ok:
                # restore_snapshot already performs internal reopen validation.
                # Run additional workflow-level verification: fresh state snapshot + validate.
                try:
                    verify_snapshot = build_model_state_snapshot(
                        normalized_doc, workspace=workspace, op_runner=op_runner
                    )
                    # Check that core inspection operations were available and validation passed.
                    verify_notes = verify_snapshot.summary.notes
                    unavailable = [n for n in verify_notes if " unavailable:" in n]
                    if unavailable:
                        validation_ok = False
                        recovery_error = f"post-recovery verification unavailable: {'; '.join(unavailable)}"
                    else:
                        # Run validate to confirm geometric validity.
                        vraw = op_runner("validate", {"document_id": normalized_doc, "workspace": ws_arg})
                        vdict = dict(vraw) if isinstance(vraw, Mapping) else {}
                        # Handle envelope format: {ok: true, result: {all_valid: ...}}
                        if vdict.get("ok") is False:
                            validation_ok = False
                            recovery_error = f"post-recovery validate failed: {vdict.get('error', 'unknown error')}"
                        else:
                            result_data = vdict.get("result", vdict)
                            validation_ok = result_data.get("all_valid", False)
                            if not validation_ok:
                                failures = result_data.get("objects", [])
                                fail_msgs = [f"{o.get('name')}: {o.get('valid')}" for o in failures if not o.get("valid")]
                                recovery_error = f"post-recovery validation failed: {'; '.join(fail_msgs) or 'invalid geometry'}"
                except Exception as exc:  # noqa: BLE001
                    validation_ok = False
                    recovery_error = f"post-recovery verification error: {exc}"

                if isinstance(restore_result, Mapping):
                    preservation_snapshot = None
                    for candidate in (restore_result.get("result"), restore_result):
                        if isinstance(candidate, Mapping) and isinstance(
                            candidate.get("preservation_snapshot"), Mapping
                        ):
                            preservation_snapshot = candidate["preservation_snapshot"]
                            break
                    if isinstance(preservation_snapshot, Mapping):
                        preservation_rev = _to_int(preservation_snapshot.get("revision"))

            if not restoration_ok:
                if restore_error is not None:
                    recovery_error = restore_error.get("message", "restore failed")
                elif isinstance(restore_result, Mapping):
                    recovery_error = restore_result.get("error", "restore failed")
                else:
                    recovery_error = "restore failed"

            recovery_info = {
                "attempted": True,
                "target_revision": pre_step_snapshot_revision,
                "restoration_ok": restoration_ok,
                "validation_ok": validation_ok,
                "preservation_snapshot_revision": preservation_rev,
                "error": recovery_error,
                "failure_kind": _classify_operation_failure(op_error),
                "original_error_code": _error_code(op_error),
            }

            if restoration_ok and validation_ok:
                # Recovery successful: mark as recovered, do not count as completed.
                any_recovered = True
                recovered_steps += 1
                operation_failures += 1
                if recovery_info["failure_kind"] == "geometry":
                    geometry_failures += 1
                else:
                    execution_failures += 1
                step_results.append(
                    WorkflowStepResult(
                        step_index=idx,
                        operation=step.operation,
                        label=step.label,
                        status="recovered",
                        ok=True,
                        result=op_result,  # Original failed operation result
                        error=_error_with_flags(
                            op_error,
                            operation_succeeded=False,
                            failure_kind=recovery_info["failure_kind"],
                        ),
                        inspection=None,
                        validation=None,
                        artifact_ref=None,
                        state_ref=None,
                        recovery=recovery_info,
                        failure_kind=recovery_info["failure_kind"],
                        geometry=step_geometry,
                    )
                )
                # Handle recovery_action: stop (default) or continue to next step.
                if step.recovery_action == "stop":
                    # Stop workflow after successful recovery; do not mark as actual failure.
                    # Remaining steps are skipped and not executed.
                    failed = True
                    for remaining_idx in range(idx + 1, len(steps)):
                        remaining_step = steps[remaining_idx]
                        step_results.append(
                            _skipped_step_result(
                                remaining_step,
                                remaining_idx,
                                reason="skipped due to earlier workflow step recovery (stop)",
                            )
                        )
                        skipped_steps += 1
                    break
                continue
            else:
                # Recovery failed: mark step as failed with recovery details.
                operation_failures += 1
                if recovery_info["failure_kind"] == "geometry":
                    geometry_failures += 1
                else:
                    execution_failures += 1
                step_results.append(
                    WorkflowStepResult(
                        step_index=idx,
                        operation=step.operation,
                        label=step.label,
                        status="failed",
                        ok=False,
                        result=op_result,
                        error=_error_with_flags(
                            op_error,
                            operation_succeeded=False,
                            recovery_failed=True,
                            recovery_error=recovery_error,
                            failure_kind=recovery_info["failure_kind"],
                            original_failure_kind=recovery_info["failure_kind"],
                        ),
                        inspection=None,
                        validation=None,
                        artifact_ref=None,
                        state_ref=None,
                        recovery=recovery_info,
                        failure_kind=recovery_info["failure_kind"],
                        geometry=step_geometry,
                    )
                )
                failed = True
                actual_failure = True
                continue

        # Non-recovery path (or recovery not enabled/triggered).
        # validate_after: honor if requested, report separately from operation success.
        validation_payload: dict[str, Any] | None = None
        validation_failed = False
        if step.validate_after:
            try:
                vraw = op_runner(
                    "validate",
                    {"document_id": normalized_doc, "workspace": ws_arg},
                )
                vdict = dict(vraw) if isinstance(vraw, Mapping) else {"value": vraw}
                # The validate operation returns an envelope with ok and result containing all_valid.
                # Check if the operation itself succeeded and if validation passed.
                if vdict.get("ok") is False:
                    validation_failed = True
                    validation_payload = {
                        "ok": False,
                        "error": vdict.get("error", {"message": "validate failed", "error_type": "ValidateError"}),
                        "operation_succeeded": operation_succeeded,
                    }
                else:
                    result_data = vdict.get("result", vdict)
                    all_valid = result_data.get("all_valid", True)
                    if not all_valid:
                        validation_failed = True
                        validation_payload = {
                            "ok": True,
                            "result": result_data,
                            "validation_failed": True,
                        }
                    else:
                        validation_payload = {"ok": True, "result": result_data}
            except Exception as exc:  # noqa: BLE001
                validation_failed = True
                validation_payload = {
                    "ok": False,
                    "error": {"message": str(exc), "error_type": type(exc).__name__},
                    "operation_succeeded": operation_succeeded,
                }

        # inspect_after: reuse existing read-only snapshot/state functionality.
        inspection_payload: dict[str, Any] | None = None
        inspection_failed = False
        artifact_ref = None
        state_ref = None
        inspect_requested = bool(step.inspect_after)
        if inspect_requested:
            try:
                snapshot = build_model_state_snapshot(
                    normalized_doc, workspace=workspace, op_runner=op_runner
                )
                artifact_ref = snapshot.artifact_ref.model_dump(mode="json")
                state_ref = snapshot.state_ref.model_dump(mode="json")
                inspection_payload = {
                    "ok": True,
                    "snapshot": snapshot.model_dump(mode="json"),
                }
                # Snapshot collection is resilient and records unavailable ops in notes;
                # if core inspection operations were unavailable, treat as inspection failure.
                unavailable_notes = [
                    n for n in snapshot.summary.notes if " unavailable:" in n
                ]
                if unavailable_notes:
                    inspection_failed = True
                    inspection_payload = {
                        "ok": False,
                        "error": {
                            "message": "; ".join(unavailable_notes),
                            "error_type": "InspectionUnavailable",
                        },
                        "operation_succeeded": operation_succeeded,
                        "snapshot": snapshot.model_dump(mode="json"),
                    }
                    artifact_ref = None
                    state_ref = None
                # If caller requested specific inspection operations (list), run them too.
                # Core snapshot operations are always collected once above; do not
                # duplicate them when requested explicitly in inspect_after.
                if not inspection_failed and isinstance(step.inspect_after, list):
                    core_snapshot_ops = {"list_objects", "get_document_hierarchy", "validate"}
                    requested_ops: dict[str, Any] = {}
                    for insp_op in step.inspect_after:
                        if not isinstance(insp_op, str):
                            raise TypeError(f"inspect_after entries must be strings: {insp_op!r}")
                        if insp_op not in OPERATIONS:
                            raise ValueError(f"unknown inspect_after operation: {insp_op!r}")
                        if insp_op in core_snapshot_ops:
                            continue
                        iraw = op_runner(
                            insp_op,
                            {"document_id": normalized_doc, "workspace": ws_arg},
                        )
                        requested_ops[insp_op] = dict(iraw) if isinstance(iraw, Mapping) else iraw
                    if requested_ops:
                        inspection_payload["operations"] = requested_ops
            except Exception as exc:  # noqa: BLE001
                inspection_failed = True
                inspection_payload = {
                    "ok": False,
                    "error": {"message": str(exc), "error_type": type(exc).__name__},
                    "operation_succeeded": operation_succeeded,
                }
                artifact_ref = None
                state_ref = None

        # Determine step outcome.
        if not operation_succeeded:
            # Operation failed and no recovery (or recovery not enabled).
            failure_kind: WorkflowFailureKind = _classify_operation_failure(op_error)
            operation_failures += 1
            if failure_kind == "geometry":
                geometry_failures += 1
            else:
                execution_failures += 1
            step_results.append(
                WorkflowStepResult(
                    step_index=idx,
                    operation=step.operation,
                    label=step.label,
                    status="failed",
                    ok=False,
                    result=op_result,
                    error=_error_with_flags(
                        op_error,
                        operation_succeeded=False,
                        failure_kind=failure_kind,
                    ),
                    inspection=None,
                    validation=None,
                    artifact_ref=None,
                    state_ref=None,
                    recovery=recovery_info,
                    failure_kind=failure_kind,
                    geometry=step_geometry,
                )
            )
            failed = True
            actual_failure = True
            continue

        if validation_failed or inspection_failed:
            # Validation/inspection failure (recovery not triggered for these by default).
            err = (
                (validation_payload or {}).get("error")
                if validation_failed
                else (inspection_payload or {}).get("error")
            )
            failure_kind: WorkflowFailureKind = "validation" if validation_failed else "inspection"
            geometry = step_geometry
            step_results.append(
                WorkflowStepResult(
                    step_index=idx,
                    operation=step.operation,
                    label=step.label,
                    status="failed",
                    ok=False,
                    result=op_result,
                    error={
                        "message": (err or {}).get("message", "post-step check failed"),
                        "error_type": (err or {}).get(
                            "error_type",
                            "ValidationAfterError" if validation_failed else "InspectionAfterError",
                        ),
                        "operation_succeeded": operation_succeeded,
                        "validation_failed": validation_failed,
                        "inspection_failed": inspection_failed,
                        "failure_kind": failure_kind,
                    },
                    inspection=inspection_payload,
                    validation=validation_payload,
                    artifact_ref=artifact_ref,
                    state_ref=state_ref,
                    recovery=None,
                    failure_kind=failure_kind,
                    geometry=geometry,
                )
            )
            failed = True
            actual_failure = True
            continue

        # Step completed successfully.
        geometry = step_geometry
        step_results.append(
            WorkflowStepResult(
                step_index=idx,
                operation=step.operation,
                label=step.label,
                status="completed",
                ok=True,
                result=op_result,
                error=None,
                inspection=inspection_payload,
                validation=validation_payload,
                artifact_ref=artifact_ref,
                state_ref=state_ref,
                recovery=None,
                failure_kind=None,
                geometry=geometry,
            )
        )
        completed_steps += 1

    # Determine overall workflow outcome.
    # P3 semantics: completed_steps counts ONLY status == "completed".
    # P4: recovered steps have ok=True but are NOT counted in completed_steps.
    if actual_failure:
        overall_ok = False
        overall_status = "failed"
    elif any_recovered:
        overall_ok = False  # Workflow did not fully complete; at least one step was recovered.
        overall_status = "recovered"
    else:
        overall_ok = True
        overall_status = "completed"

    final_artifact = None
    try:
        final_artifact = build_document_artifact_ref(
            normalized_doc, workspace=workspace
        ).model_dump(mode="json")
    except Exception:  # noqa: BLE001
        final_artifact = None

    top_error = None
    if not overall_ok:
        # Surface first failing step error for convenience.
        for sr in step_results:
            if sr.status == "failed" and sr.error:
                top_error = dict(sr.error)
                break

    return WorkflowResult(
        ok=overall_ok,
        status=overall_status,
        document_id=normalized_doc,
        workspace_root=workspace_root,
        total_steps=len(steps),
        completed_steps=completed_steps,
        executed_steps=executed_steps,
        skipped_steps=skipped_steps,
        recovered_steps=recovered_steps,
        operation_failures=operation_failures,
        execution_failures=execution_failures,
        geometry_failures=geometry_failures,
        warning_steps=warning_steps,
        no_effect_steps=no_effect_steps,
        steps=step_results,
        error=top_error,
        artifact_ref=final_artifact,
    )