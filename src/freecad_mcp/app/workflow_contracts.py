"""Additive workflow/capability contracts for M19 Method A planning and discovery.

P1 provides typed, serializable contracts and read-only capability discovery only.
No workflow execution, model-state snapshot composition, or recovery behavior.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

WorkflowFailureKind = Literal[
    "execution",
    "geometry",
    "validation",
    "inspection",
    "recovery",
    "pre_step",
]


class OperationCapability(BaseModel):
    """Discovery metadata for one registered MCP tool/capability."""

    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(description="Registered MCP tool name.")
    title: Optional[str] = Field(
        default=None, description="Human-readable tool title when provided."
    )
    description: str = Field(description="Tool description from MCP registration.")
    input_schema: dict[str, Any] = Field(
        description="JSON Schema object describing the tool input payload."
    )
    output_schema: Optional[dict[str, Any]] = Field(
        default=None,
        description="JSON Schema describing structured output when available.",
    )
    operation_name: Optional[str] = Field(
        default=None,
        description=(
            "Underlying allowlisted FreeCAD bridge/runner operation name when "
            "this capability maps to one."
        ),
    )
    kind: Literal["modeling_operation", "diagnostic", "taiga", "workflow"] = Field(
        description="Capability category derived from registration/operation metadata."
    )


class CapabilityCatalog(BaseModel):
    """Deterministic catalog of registered MCP capabilities."""

    model_config = ConfigDict(extra="forbid")

    server_name: str = Field(description="MCP server name.")
    server_version: str = Field(description="freecad-mcp package version.")
    tools: list[OperationCapability] = Field(
        description="Capabilities derived from currently registered MCP tools."
    )
    operation_tools: list[str] = Field(
        description="Tool names that map to allowlisted bridge/runner operations."
    )
    non_operation_tools: list[str] = Field(
        description="Tool names that do not execute a bridge/runner operation."
    )


class WorkflowStepRequest(BaseModel):
    """Typed request for one future Method A workflow step (shape only in P1)."""

    model_config = ConfigDict(extra="forbid")

    operation: str = Field(
        description="Allowlisted operation or registered tool name for the step."
    )
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Operation parameters as a JSON object.",
    )
    label: Optional[str] = Field(
        default=None, description="Optional human-readable step label."
    )
    inspect_after: bool | list[str] = Field(
        default=False,
        description=(
            "Requested post-step inspection behavior. False/empty disables. True "
            "collects the core model-state snapshot (list_objects, "
            "get_document_hierarchy, validate) via existing read-only operations. "
            "A list collects that same snapshot and may additionally request extra "
            "allowlisted read-only inspection operations (executed once, with core "
            "snapshot operations not duplicated) reported separately under "
            "inspection.operations."
        ),
    )
    validate_after: bool = Field(
        default=False,
        description=(
            "Request existing 'validate' operation after the step. Reported "
            "separately from operation success/failure."
        ),
    )
    recover_on_failure: bool = Field(
        default=False,
        description=(
            "Attempt snapshot recovery if the operation fails. When enabled, "
            "the step will first save the document and create a pre-step snapshot. "
            "If the operation then fails, that exact snapshot is restored and verified. "
            "Disabled by default."
        ),
    )
    recovery_action: Literal["stop", "continue"] = Field(
        default="stop",
        description=(
            "After successful recovery: 'stop' workflow (default) or 'continue' "
            "to the next step without retrying the failed operation."
        ),
    )


class WorkflowStepResult(BaseModel):
    """Typed result contract for one Method A workflow step (M19 P3 execution)."""

    model_config = ConfigDict(extra="forbid")

    step_index: int = Field(description="Zero-based step index in workflow order.")
    operation: str = Field(description="Requested operation/tool name.")
    label: Optional[str] = Field(default=None, description="Optional step label.")
    status: Literal[
        "pending", "running", "completed", "failed", "skipped", "recovered"
    ] = Field(
        description=(
            "Step lifecycle status. 'completed' means the operation and any "
            "requested post-step checks succeeded. 'failed' means the operation "
            "or a requested post-step check failed (see error/inspection/validation "
            "and error.operation_succeeded). 'skipped' means not executed due to an "
            "earlier failure. 'recovered' means the operation failed but a pre-step "
            "snapshot was successfully restored and verified; the original operation "
            "did not complete."
        )
    )
    ok: bool = Field(
        description=(
            "Whether the step completed successfully including requested post-step "
            "checks. True for 'completed' and 'recovered' steps. False for failed "
            "and skipped steps."
        )
    )
    result: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Structured operation result payload when the operation executed "
            "successfully (present even if a later post-step check fails)."
        ),
    )
    error: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Structured error payload for operation or post-step check failure, "
            "or skipped-step reason. Post-step failures may include "
            "operation_succeeded, validation_failed, inspection_failed flags."
        ),
    )
    inspection: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Inspect-after outcome when requested: ok flag, snapshot "
            "(core ModelStateSnapshot) and optional operations map for extra "
            "requested inspections, or error details. Distinguishable from "
            "operation and validation results."
        ),
    )
    validation: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Validate-after result payload/error when requested; reported separately "
            "from operation success."
        ),
    )
    artifact_ref: Optional[dict[str, Any]] = Field(
        default=None,
        description="Artifact/revision reference fields for workflow results.",
    )
    state_ref: Optional[dict[str, Any]] = Field(
        default=None,
        description="State/freshness reference fields for workflow results.",
    )
    recovery: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
"Recovery attempt details when recover_on_failure was True and recovery "
            "was attempted. Contains: attempted (bool), target_revision (int), "
            "restoration_ok (bool), validation_ok (bool), "
            "preservation_snapshot_revision (int | None), error (str | None), "
            "failure_kind (str), and original_error_code (str | None)."
        )
    )
    failure_kind: WorkflowFailureKind | None = Field(
        default=None,
        description=(
            "Classifies the step failure: 'execution' for a non-geometric operation "
            "failure, 'geometry' for a Boolean postcondition/geometry rejection, "
            "'validation'/'inspection' for post-step check failures, 'recovery' reserved "
            "for workflow-internal recovery orchestration failures (not currently "
            "produced; a failed recovery preserves the original failure kind and "
            "records details under recovery/error), and 'pre_step' for pre-step "
            "save/snapshot or request-preparation failures. None for completed/"
            "skipped steps."
        ),
    )
    geometry: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Normalized geometry information and warnings captured from the "
            "operation result when available (for example Boolean result volume, "
            "solid/face/edge counts, bounding box, volume deltas, and warnings "
            "such as 'no effective volume change' or multi-solid warnings). "
            "None when the operation did not report geometry information."
        ),
    )


class WorkflowResult(BaseModel):
    """Typed aggregate result contract for Method A workflow execution (M19 P3)."""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(
        description=(
            "Overall workflow success flag. True only when every requested step "
            "completed successfully including requested post-step checks."
        )
    )
    status: Literal["pending", "running", "completed", "failed", "cancelled", "recovered"] = Field(
        description=(
            "Overall workflow lifecycle status. 'completed' means all steps "
            "completed. 'recovered' means at least one step was recovered and "
            "no later steps failed. 'failed' includes operation and "
            "post-step validation/inspection failures, or a recovery failure."
        )
    )
    document_id: Optional[str] = Field(
        default=None, description="Normalized workflow document identifier, when applicable."
    )
    workspace_root: Optional[str] = Field(
        default=None, description="Absolute workspace root used for workflow execution."
    )
    total_steps: int = Field(description="Total number of requested steps.")
    completed_steps: int = Field(
        description=(
            "Number of steps with status 'completed' (operation and all requested "
            "post-step checks succeeded). Recovered, failed, and skipped steps are not counted."
        )
    )
    executed_steps: int = Field(
        default=0,
        description=(
            "Number of steps that were reached and processed, excluding steps "
            "skipped after an earlier failure. Includes completed, failed, and "
            "recovered steps."
        ),
    )
    skipped_steps: int = Field(
        default=0,
        description="Number of steps not executed because an earlier step failed.",
    )
    recovered_steps: int = Field(
        default=0,
        description="Number of steps that failed but were successfully restored from a pre-step snapshot.",
    )
    operation_failures: int = Field(
        default=0,
        description=(
            "Number of steps whose selected operation was invoked and returned a "
            "failure, including original failures that were later recovered."
        ),
    )
    execution_failures: int = Field(
        default=0,
        description="Number of operation failures that were not geometric postcondition failures.",
    )
    geometry_failures: int = Field(
        default=0,
        description=(
            "Number of operation failures caused by geometric postconditions "
            "(Boolean no-effect, invalid/empty/unexpected volume or solid count, "
            "or geometric postcondition failure)."
        ),
    )
    warning_steps: int = Field(
        default=0,
        description=(
            "Number of executed steps whose reported geometry included warnings "
            "(for example multi-solid results without the single-solid requirement). "
            "Counts apply to every executed step (completed, recovered, or failed "
            "with an operation result carrying geometry/warnings), not only "
            "completed steps."
        ),
    )
    no_effect_steps: int = Field(
        default=0,
        description=(
            "Number of executed steps whose reported geometry explicitly indicated "
            "no effective volume change. Counts apply to every executed step "
            "(completed, recovered, or failed with an operation result carrying "
            "the warning), not only completed steps."
        ),
    )
    steps: list[WorkflowStepResult] = Field(
        default_factory=list, description="Per-step results in execution order."
    )
    error: Optional[dict[str, Any]] = Field(
        default=None, description="Top-level workflow error when applicable."
    )
    artifact_ref: Optional[dict[str, Any]] = Field(
        default=None, description="Final artifact/revision reference when available."
    )


class DocumentArtifactRef(BaseModel):
    """Normalized reference to a workspace document artifact and revision metadata.

    Distinguishes document identity, persisted artifact information, and available
    revision metadata obtained from existing workspace sidecars/files. This does not
    imply that an in-memory model snapshot has been saved unless persisted fields
    explicitly indicate a saved artifact exists.
    """

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(description="Validated workspace document identifier.")
    workspace_root: str = Field(
        description="Absolute workspace root used to resolve artifact paths."
    )
    fcstd_path: Optional[str] = Field(
        default=None,
        description="Expected/known .fcstd path for the document, when resolvable.",
    )
    fcstd_exists: bool = Field(
        description="True when the .fcstd artifact exists at fcstd_path."
    )
    meta_path: Optional[str] = Field(
        default=None,
        description="Path to the document metadata sidecar (.meta.json), when resolvable.",
    )
    meta_exists: bool = Field(
        description="True when the metadata sidecar exists at meta_path."
    )
    revision: Optional[int] = Field(
        default=None,
        description="Document revision from persisted metadata sidecar, when available.",
    )
    created_at: Optional[str] = Field(
        default=None, description="Creation timestamp from metadata sidecar, when available."
    )
    last_saved_at: Optional[str] = Field(
        default=None, description="Last save timestamp from metadata sidecar, when available."
    )
    last_modified_at: Optional[str] = Field(
        default=None,
        description="Last modification timestamp from metadata sidecar, when available.",
    )
    latest_snapshot_revision: Optional[int] = Field(
        default=None,
        description="Highest revision found among workspace snapshots for this document.",
    )
    latest_snapshot_path: Optional[str] = Field(
        default=None,
        description="Path to the latest snapshot .fcstd, when snapshots exist.",
    )
    snapshot_count: int = Field(
        default=0,
        description="Number of workspace snapshots found for this document.",
    )


class ModelStateReference(BaseModel):
    """Reference identifying the described model state snapshot."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(description="Validated workspace document identifier.")
    workspace_root: str = Field(
        description="Absolute workspace root associated with the snapshot."
    )
    revision: Optional[int] = Field(
        default=None,
        description=(
            "Live snapshot revision, populated only when the implementation can "
            "establish that the live snapshot corresponds to an exact persisted "
            "revision. None when correspondence is not independently established."
        ),
    )
    freshness: Literal["live_inspection", "unknown"] = Field(
        description=(
            "How the model state was obtained. 'live_inspection' means gathered via "
            "existing bridge operations during this request."
        )
    )
    collected_at: str = Field(
        description="UTC ISO-8601 timestamp when the snapshot was assembled."
    )


class ObjectStateSummary(BaseModel):
    """Bounded, agent-facing summary of one document object."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Stable internal object name.")
    type: str = Field(description="FreeCAD TypeId.")
    label: Optional[str] = Field(
        default=None, description="User-facing label, when available."
    )
    shape_type: Optional[str] = Field(
        default=None, description="Shape type, when reported."
    )
    volume: Optional[float] = Field(
        default=None, description="Volume, when reported."
    )
    valid: Optional[bool] = Field(
        default=None,
        description="Per-object validity from validation results, when available.",
    )


class ModelStateSummary(BaseModel):
    """Concise structured summary of document/model state."""

    model_config = ConfigDict(extra="forbid")

    object_count: int = Field(description="Number of listed document objects.")
    root_hierarchy_count: int = Field(
        description="Number of root nodes in the ownership hierarchy, when available."
    )
    all_valid: Optional[bool] = Field(
        default=None,
        description="Overall validity from validate_document, when available.",
    )
    objects: list[ObjectStateSummary] = Field(
        default_factory=list,
        description="Bounded per-object summaries in deterministic name order.",
    )
    hierarchy_available: bool = Field(
        description="True when ownership hierarchy data was obtained."
    )
    validation_available: bool = Field(
        description="True when validation results were obtained."
    )
    truncated: bool = Field(
        default=False,
        description="True when object summaries were bounded/truncated.",
    )
    notes: list[str] = Field(
        default_factory=list,
        description="Explicit notes about unavailable, missing, or bounded information.",
    )


class ModelStateSnapshot(BaseModel):
    """Concise snapshot of current document/model state with artifact references."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(description="Validated workspace document identifier.")
    workspace_root: str = Field(
        description="Absolute workspace root associated with the snapshot."
    )
    state_ref: ModelStateReference = Field(
        description="Reference describing this collected model state snapshot."
    )
    artifact_ref: DocumentArtifactRef = Field(
        description="Normalized document/persisted artifact and revision references."
    )
    summary: ModelStateSummary = Field(
        description="Bounded, structured model-state summary."
    )


__all__ = [
    "CapabilityCatalog",
    "DocumentArtifactRef",
    "ModelStateReference",
    "ModelStateSnapshot",
    "ModelStateSummary",
    "ObjectStateSummary",
    "OperationCapability",
    "WorkflowResult",
    "WorkflowStepRequest",
    "WorkflowStepResult",
]
