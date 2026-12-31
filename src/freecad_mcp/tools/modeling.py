"""MCP modeling tools for freecad-mpy.

Typed, validated modeling operations built on top of the
:class:`~freecad_mcp.freecad_bridge.FreeCadBridge`. Each tool validates
its inputs before delegating to the bridge, and returns structured
:class:`~pydantic.BaseModel` results.

All operations are explicit and bounded; no arbitrary Python code is
executed inside FreeCAD from the parent process.
"""

from __future__ import annotations

import json
import math
import sys
import uuid
from collections.abc import Mapping
from typing import Any, List, Literal, Optional, cast

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field, field_validator

from freecad_mcp.app.contracts import BuildRequest
from freecad_mcp.app.direct import DirectBackend, validate_direct_request
from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import FreeCadBridge, FreeCadOperationError
from freecad_mcp.freecad_bridge.workspace import (
    Workspace,
    validate_document_id,
)


# ---------------------------------------------------------------------------
# Whitelisted property names per object type (used for manual validation)
# ---------------------------------------------------------------------------

_BOX_PROPS = {"Length", "Width", "Height"}
_CYLINDER_PROPS = {"Radius", "Height"}

_WIRE_CONNECT_TOLERANCE = 1e-6


def _parse_wire_point(value: Any, field_name: str) -> tuple[float, float, float]:
    """Parse a {x, y, z} point dict into a tuple of three finite floats."""
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an object with 'x', 'y', 'z'.")
    try:
        px = float(value.get("x"))
        py = float(value.get("y"))
        pz = float(value.get("z"))
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} coordinates must be numeric.")
    for name, val in (("x", px), ("y", py), ("z", pz)):
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"{field_name}.{name} must be a finite number.")
    return (px, py, pz)

# ---------------------------------------------------------------------------
# Output schemas
# ---------------------------------------------------------------------------


class ObjectInfo(BaseModel):
    """Information about a single document object."""

    name: str = Field(
        description=(
            "Object name inside FreeCAD (the internal Name). This is the stable "
            "object identity within a document: it is set at creation, is not "
            "changed by editing the mutable Label, and persists across save/reopen."
        )
    )
    type: str = Field(description="FreeCAD TypeId, e.g. 'Part::Box'.")
    label: Optional[str] = Field(
        default=None,
        description=(
            "User-facing Label. Mutable and not a stable identity; it can be "
            "changed at any time and is not guaranteed unique. Prefer ``name`` "
            "for object references in subsequent operations."
        ),
    )
    shape_type: Optional[str] = Field(
        default=None, description="Shape.ShapeType if available (e.g. 'Solid')."
    )
    volume: Optional[float] = Field(
        default=None, description="Shape.Volume if available."
    )
    length: Optional[float] = Field(default=None, description="Length in mm.")
    width: Optional[float] = Field(default=None, description="Width in mm.")
    height: Optional[float] = Field(default=None, description="Height in mm.")
    radius: Optional[float] = Field(
        default=None, description="Radius in mm (cylinders)."
    )
    depends_on: list[str] = Field(
        default_factory=list,
        description=(
            "Names of objects this object depends on (native OutList). "
            "Stable internal object names, not mutable Labels."
        ),
    )
    depended_on_by: list[str] = Field(
        default_factory=list,
        description=(
            "Names of objects that depend on this object (native InList). "
            "Stable internal object names, not mutable Labels."
        ),
    )
    placement_x: Optional[float] = Field(
        default=None, description="Placement translation X in mm, when available."
    )
    placement_y: Optional[float] = Field(
        default=None, description="Placement translation Y in mm, when available."
    )
    placement_z: Optional[float] = Field(
        default=None, description="Placement translation Z in mm, when available."
    )
    rotation_quaternion: Optional[list[float]] = Field(
        default=None,
        description=(
            "Placement rotation as a quaternion [x, y, z, w], when available. "
            "Omitted/null when the object has no readable Placement."
        ),
    )
    rotation_axis: Optional[list[float]] = Field(
        default=None,
        description=(
            "Placement rotation axis [x, y, z] (axis-angle form), when available. "
            "Omitted/null when the object has no readable Placement."
        ),
    )
    rotation_angle_deg: Optional[float] = Field(
        default=None,
        description=(
            "Placement rotation angle in degrees (axis-angle form), when "
            "available. Omitted/null when the object has no readable Placement."
        ),
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None,
        description=(
            "Object bounding box with keys xmin/xmax/ymin/ymax/zmin/zmax and "
            "x_length/y_length/z_length, when a readable Shape exists. "
            "Omitted/null when unavailable."
        ),
    )


class DocumentList(BaseModel):
    """Result of listing objects in a document."""

    document_id: str = Field(description="Validated document identifier (document identity).")
    objects: list[ObjectInfo] = Field(description="List of objects with basic info.")
    all_valid: Optional[bool] = Field(
        default=None, description="True if validate_document reports all OK."
    )
    revision: Optional[int] = Field(
        default=None,
        description="Document metadata revision from the .meta.json sidecar (owned by workspace.py).",
    )
    created_at: Optional[str] = Field(
        default=None,
        description="Document creation timestamp (ISO-8601) from the .meta.json sidecar.",
    )
    last_saved_at: Optional[str] = Field(
        default=None,
        description="Last save timestamp (ISO-8601) from the .meta.json sidecar.",
    )
    last_modified_at: Optional[str] = Field(
        default=None,
        description="Last modification timestamp (ISO-8601) from the .meta.json sidecar.",
    )


class HierarchyNode(BaseModel):
    """A single node in the document ownership hierarchy."""

    name: str = Field(description="Object name (internal FreeCAD Name).")
    type: str = Field(description="FreeCAD TypeId, e.g. 'PartDesign::Body'.")
    label: Optional[str] = Field(default=None, description="User-facing Label.")
    is_tip: Optional[bool] = Field(default=None, description="True if this feature is the current Body.Tip.")
    tip_name: Optional[str] = Field(default=None, description="For Body: name of the current Tip feature.")
    children: Optional[list["HierarchyNode"]] = Field(
        default=None, description="Child nodes in ownership hierarchy (Body.Group, Assembly components, JointGroup joints)."
    )
    joint_group: Optional["HierarchyNode"] = Field(
        default=None, description="For Assembly: the JointGroup sub-node with joints and grounded joints."
    )


class DocumentHierarchy(BaseModel):
    """Result of get_document_hierarchy: the full ownership tree."""

    document_id: str = Field(description="Validated document identifier.")
    hierarchy: list[HierarchyNode] = Field(description="Root-level hierarchy nodes.")


# Rebuild forward references
HierarchyNode.model_rebuild()


class PlacementInfo(BaseModel):
    """Placement of a single document object."""

    position: Optional[list[float]] = Field(
        default=None,
        description="Translation [x, y, z] in millimetres, when a Placement is readable.",
    )
    rotation_quaternion: Optional[list[float]] = Field(
        default=None,
        description="Rotation as quaternion [x, y, z, w], when available.",
    )
    rotation_axis: Optional[list[float]] = Field(
        default=None,
        description="Rotation axis [x, y, z] (axis-angle form), when available.",
    )
    rotation_angle_deg: Optional[float] = Field(
        default=None,
        description="Rotation angle in degrees (axis-angle form), when available.",
    )


class BoundingBoxInfo(BaseModel):
    """Bounding box of a shape."""

    xmin: Optional[float] = Field(default=None, description="Minimum X of the bounding box.")
    xmax: Optional[float] = Field(default=None, description="Maximum X of the bounding box.")
    ymin: Optional[float] = Field(default=None, description="Minimum Y of the bounding box.")
    ymax: Optional[float] = Field(default=None, description="Maximum Y of the bounding box.")
    zmin: Optional[float] = Field(default=None, description="Minimum Z of the bounding box.")
    zmax: Optional[float] = Field(default=None, description="Maximum Z of the bounding box.")
    x_length: Optional[float] = Field(default=None, description="Bounding-box length along X.")
    y_length: Optional[float] = Field(default=None, description="Bounding-box length along Y.")
    z_length: Optional[float] = Field(default=None, description="Bounding-box length along Z.")


class GeometryInfo(BaseModel):
    """Selected geometric metadata of a shape, when readable."""

    shape_type: Optional[str] = Field(
        default=None, description="Shape.ShapeType (e.g. 'Solid', 'Wire')."
    )
    is_valid: Optional[bool] = Field(default=None, description="Whether the shape is valid.")
    solid_count: Optional[int] = Field(default=None, description="Number of solids in the shape.")
    face_count: Optional[int] = Field(default=None, description="Number of faces.")
    edge_count: Optional[int] = Field(default=None, description="Number of edges.")
    vertex_count: Optional[int] = Field(default=None, description="Number of vertices.")
    volume: Optional[float] = Field(default=None, description="Shape volume in mm^3.")
    bounding_box: Optional[BoundingBoxInfo] = Field(
        default=None, description="Shape bounding box, when available."
    )


class DocumentObjectInfo(BaseModel):
    """Inventory entry for a single document object."""

    name: str = Field(description="Object name (internal FreeCAD Name).")
    label: Optional[str] = Field(default=None, description="User-facing Label.")
    type_id: str = Field(description="FreeCAD TypeId, e.g. 'Part::Box'.")
    parents: list[str] = Field(
        default_factory=list, description="Names of direct container(s), if any."
    )
    children: list[str] = Field(
        default_factory=list, description="Names of direct Group children, if any."
    )
    group_members: list[str] = Field(
        default_factory=list,
        description="Names of Group members, when this object is a container.",
    )
    body_membership: Optional[str] = Field(
        default=None,
        description="Name of the PartDesign::Body containing this object, if any.",
    )
    depends_on: list[str] = Field(
        default_factory=list,
        description="Names of objects this object references (native OutList).",
    )
    depended_on_by: list[str] = Field(
        default_factory=list,
        description="Names of objects that reference this object (native InList).",
    )
    geometry: Optional[GeometryInfo] = Field(
        default=None,
        description="Selected geometric metadata, when available and requested.",
    )
    placement: Optional[PlacementInfo] = Field(
        default=None,
        description="Placement and rotation, when available and requested.",
    )
    inspection_error: Optional[str] = Field(
        default=None,
        description="Per-object inspection error, if any; other objects are still reported.",
    )


class InspectDocumentParams(BaseModel):
    """Parameters for freecad_inspect_document."""

    document_id: str = Field(description="Document to inventory.")
    include_geometry: bool = Field(
        default=True, description="Include per-object geometric metadata."
    )
    include_placement: bool = Field(
        default=True, description="Include per-object placement and rotation."
    )
    include_dependencies: bool = Field(
        default=True, description="Include dependency references (InList / OutList)."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class InspectDocumentResult(BaseModel):
    """Result of freecad_inspect_document: complete document inventory."""

    document_id: str = Field(description="Validated document identifier.")
    object_count: int = Field(description="Number of objects in the document.")
    root_objects: list[str] = Field(
        description="Names of root objects (containers and ungrouped objects)."
    )
    objects: list[DocumentObjectInfo] = Field(
        description="One entry per document object, ordered by name."
    )


class ValidationResult(BaseModel):
    """Result of validate_document."""

    document_id: str = Field(description="Validated document identifier.")
    all_valid: bool = Field(description="True if every object passes geometry checks.")
    objects: list[dict[str, Any]] = Field(
        description="Per-object validity results."
    )


class ValidateReopenResult(BaseModel):
    """Result of validate_reopen."""

    document_id: str = Field(description="Validated document identifier.")
    checks: list[dict[str, Any]] = Field(
        description="Per-check results with name, passed flag and detail text."
    )
    all_passed: bool = Field(description="True if every persistence check passed.")
    failures: list[str] = Field(description="Human-readable descriptions of failed checks.")
    object_count: int = Field(description="Number of objects present after reopen.")
    before_object_count: int = Field(description="Number of objects present before reopen.")
    after_object_count: int = Field(description="Number of objects present after reopen.")
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before reopen."
    )


class StepExportResult(BaseModel):
    """Result of export_step."""

    document_id: str = Field(description="Validated document identifier.")
    step_path: str = Field(description="Absolute path to the exported STEP file.")
    exported_count: int = Field(description="Number of objects exported.")
    success: bool = Field(description="Whether the export completed without error.")


class SaveDocumentResult(BaseModel):
    """Result of saving a document."""

    document_id: str = Field(description="Validated document identifier.")
    saved_path: str = Field(description="Absolute path to the saved FreeCAD document.")
    revision: Optional[int] = Field(
        default=None, description="Document metadata revision after the save, when available."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the save and revision increment."
    )


class BooleanCutResult(BaseModel):
    """Result of boolean_cut."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the new Boolean-cut result object.")
    base_object: str = Field(description="Name of the object the cut was applied to.")
    tool_object: str = Field(description="Name of the object subtracted from the base.")
    type: str = Field(description="FreeCAD TypeId of the result object.")
    shape_type: str = Field(description="Shape.ShapeType of the resulting shape.")
    volume: float = Field(description="Volume of the resulting shape in mm^3.")
    length: Optional[float] = Field(default=None, description="Bounding-box length in mm.")
    width: Optional[float] = Field(default=None, description="Bounding-box width in mm.")
    height: Optional[float] = Field(default=None, description="Bounding-box height in mm.")


class BooleanFuseResult(BaseModel):
    """Result of boolean_fuse."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the new Boolean-fuse result object.")
    base_object: str = Field(description="Name of the first object fused.")
    tool_object: str = Field(description="Name of the second object fused into the base.")
    type: str = Field(description="FreeCAD TypeId of the result object.")
    shape_type: str = Field(description="Shape.ShapeType of the resulting shape.")
    volume: float = Field(description="Volume of the resulting shape in mm^3.")
    length: Optional[float] = Field(default=None, description="Bounding-box length in mm.")
    width: Optional[float] = Field(default=None, description="Bounding-box width in mm.")
    height: Optional[float] = Field(default=None, description="Bounding-box height in mm.")


class BooleanCommonResult(BaseModel):
    """Result of boolean_common."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the new Boolean-common result object.")
    base_object: str = Field(description="Name of the first object intersected.")
    tool_object: str = Field(description="Name of the second object intersected with the base.")
    type: str = Field(description="FreeCAD TypeId of the result object.")
    shape_type: str = Field(description="Shape.ShapeType of the resulting shape.")
    volume: float = Field(description="Volume of the resulting shape in mm^3.")
    length: Optional[float] = Field(default=None, description="Bounding-box length in mm.")
    width: Optional[float] = Field(default=None, description="Bounding-box width in mm.")
    height: Optional[float] = Field(default=None, description="Bounding-box height in mm.")


class CreateSketchResult(BaseModel):
    """Result of create_sketch."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the new Sketch object.")
    type: str = Field(description="FreeCAD TypeId, 'Sketcher::SketchObject'.")
    plane: str = Field(description="Initial sketch plane, e.g. 'XY'.")
    edges: int = Field(description="Number of Sketcher geometries in the sketch (0 on creation).")
    placement: Optional[dict[str, Any]] = Field(
        default=None, description="Sketch placement base and rotation, if available."
    )


class CreateBodyResult(BaseModel):
    """Result of create_body."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the new Body object.")
    type: str = Field(description="FreeCAD TypeId, 'PartDesign::Body'.")
    features: int = Field(description="Number of features in the Body (0 on creation).")
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the Body was created."
    )


class SketchAddRectangleResult(BaseModel):
    """Result of sketch_add_rectangle."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the rectangle was added to.")
    x: float = Field(description="X coordinate of the lower-left corner in millimetres.")
    y: float = Field(description="Y coordinate of the lower-left corner in millimetres.")
    width: float = Field(description="Rectangle width in millimetres.")
    height: float = Field(description="Rectangle height in millimetres.")
    edges_added: int = Field(description="Number of line segments added (4).")
    total_edges: Optional[int] = Field(
        default=None, description="Total Sketcher geometries in the sketch after adding the rectangle."
    )


class SketchAddCircleResult(BaseModel):
    """Result of sketch_add_circle."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the circle was added to.")
    center_x: float = Field(description="X coordinate of the circle centre in millimetres.")
    center_y: float = Field(description="Y coordinate of the circle centre in millimetres.")
    radius: float = Field(description="Circle radius in millimetres.")
    edges_added: int = Field(description="Number of geometries added (1).")
    total_edges: Optional[int] = Field(
        default=None, description="Total Sketcher geometries in the sketch after adding the circle."
    )


class SketchAddTriangleResult(BaseModel):
    """Result of sketch_add_triangle."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the triangle was added to.")
    x1: float = Field(description="X coordinate of the first vertex in millimetres.")
    y1: float = Field(description="Y coordinate of the first vertex in millimetres.")
    x2: float = Field(description="X coordinate of the second vertex in millimetres.")
    y2: float = Field(description="Y coordinate of the second vertex in millimetres.")
    x3: float = Field(description="X coordinate of the third vertex in millimetres.")
    y3: float = Field(description="Y coordinate of the third vertex in millimetres.")
    edges_added: int = Field(description="Number of line segments added (3).")
    total_edges: Optional[int] = Field(
        default=None, description="Total Sketcher geometries in the sketch after adding the triangle."
    )


class SketchAddEllipseResult(BaseModel):
    """Result of sketch_add_ellipse."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the ellipse was added to.")
    center_x: float = Field(description="X coordinate of the ellipse centre in millimetres.")
    center_y: float = Field(description="Y coordinate of the ellipse centre in millimetres.")
    major_radius: float = Field(description="Major radius of the ellipse in millimetres.")
    minor_radius: float = Field(description="Minor radius of the ellipse in millimetres.")
    edges_added: int = Field(description="Number of geometries added (1).")
    total_edges: Optional[int] = Field(
        default=None, description="Total Sketcher geometries in the sketch after adding the ellipse."
    )


class SketchAddRegularPolygonResult(BaseModel):
    """Result of sketch_add_regular_polygon."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the polygon was added to.")
    center_x: float = Field(description="X coordinate of the polygon centre in millimetres.")
    center_y: float = Field(description="Y coordinate of the polygon centre in millimetres.")
    radius: float = Field(description="Circumradius of the regular polygon in millimetres.")
    sides: int = Field(description="Number of sides of the regular polygon.")
    rotation_deg: float = Field(description="Rotation of the first vertex counter-clockwise from +X, in degrees.")
    edges_added: int = Field(description="Number of line segments added (equal to sides).")
    total_edges: Optional[int] = Field(
        default=None, description="Total Sketcher geometries in the sketch after adding the polygon."
    )


class SketchAddPolygonResult(BaseModel):
    """Result of sketch_add_polygon."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the polygon was added to.")
    edges_added: int = Field(description="Number of line segments added (equal to vertex count).")
    total_edges: Optional[int] = Field(
        default=None, description="Total Sketcher geometries in the sketch after adding the polygon."
    )


class InspectSketchResult(BaseModel):
    """Result of inspect_sketch."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the inspected sketch.")
    type: str = Field(description="FreeCAD TypeId, e.g. 'Sketcher::SketchObject'.")
    geometry_count: int = Field(description="Number of geometry objects in the sketch.")
    constraint_count: Optional[int] = Field(description="Number of constraints in the sketch.")
    geometries: list[dict[str, Any]] = Field(description="Per-geometry inspection details.")
    constraints: list[dict[str, Any]] = Field(
        default=[], description="Per-constraint inspection details (index, type, name, first, second, third, value, is_active, driving)."
    )
    placement: dict[str, Any] = Field(
        default={}, description="Sketch placement (X/Y/Z) if available, otherwise empty."
    )
    fully_constrained: Optional[bool] = Field(
        default=None, description="Whether the sketch is fully constrained by the solver."
    )
    degrees_of_freedom: Optional[int] = Field(
        default=None, description="Solver degrees of freedom (DoF) remaining in the sketch."
    )


class InspectSketchProfilesParams(BaseModel):
    """Parameters for inspecting profiles in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to inspect profiles in.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class InspectSketchProfilesResult(BaseModel):
    """Result of inspect_sketch_profiles."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the inspected sketch.")
    geometry_count: int = Field(description="Number of geometry objects in the sketch.")
    profile_count: int = Field(description="Total number of profiles (faces + wires) found.")
    usable_profile_count: int = Field(description="Number of profiles that are both closed and valid.")
    profiles: list[dict[str, Any]] = Field(
        description="Per-profile inspection details (index, type, subelement, closed, valid, geometry_indices)."
    )


class SelectSketchProfileParams(BaseModel):
    """Parameters for selecting a specific profile in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch containing the profile.")
    profile_index: int = Field(
        description="Zero-based index of the profile to select (from inspect_sketch_profiles)."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SelectSketchProfileResult(BaseModel):
    """Result of select_sketch_profile."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch containing the profile.")
    profile_index: int = Field(description="Zero-based index of the selected profile.")
    subelement: str = Field(description="FreeCAD subelement reference (e.g. 'Face1', 'Wire1').")
    type: str = Field(description="Profile type: 'face' or 'wire'.")
    closed: bool = Field(description="Whether the profile is closed.")
    valid: bool = Field(description="Whether the profile is valid.")
    geometry_indices: list[int] = Field(description="Zero-based geometry indices referenced by the profile.")
    usable: bool = Field(description="Whether the profile is usable (closed and valid).")


class SketchDeleteGeometryResult(BaseModel):
    """Result of sketch_delete_geometry."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the geometry was deleted from.")
    deleted_index: int = Field(description="Zero-based index of the deleted geometry.")
    geometry_count: int = Field(description="Number of geometries remaining in the sketch after deletion.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before deletion."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after deletion."
    )


class SketchEditLineResult(BaseModel):
    """Result of sketch_edit_line."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the line was edited in.")
    geometry_index: int = Field(description="Zero-based index of the edited line geometry.")
    start_x: float = Field(description="New start X coordinate in millimetres.")
    start_y: float = Field(description="New start Y coordinate in millimetres.")
    end_x: float = Field(description="New end X coordinate in millimetres.")
    end_y: float = Field(description="New end Y coordinate in millimetres.")
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchEditCircleResult(BaseModel):
    """Result of sketch_edit_circle."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the circle was edited in.")
    geometry_index: int = Field(description="Zero-based index of the edited circle geometry.")
    center_x: float = Field(description="New center X coordinate in millimetres.")
    center_y: float = Field(description="New center Y coordinate in millimetres.")
    radius: float = Field(description="New circle radius in millimetres.")
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchEditEllipseResult(BaseModel):
    """Result of sketch_edit_ellipse."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the ellipse was edited in.")
    geometry_index: int = Field(description="Zero-based index of the edited ellipse geometry.")
    center_x: float = Field(description="New center X coordinate in millimetres.")
    center_y: float = Field(description="New center Y coordinate in millimetres.")
    major_radius: float = Field(description="New major (semi-axis) radius in millimetres.")
    minor_radius: float = Field(description="New minor (semi-axis) radius in millimetres.")
    rotation_deg: float = Field(description="Major-axis rotation counter-clockwise from +X, in degrees.")
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchEditRectangleResult(BaseModel):
    """Result of sketch_edit_rectangle."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the rectangle was edited in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the edited rectangle."
    )
    x: float = Field(description="New lower-left X coordinate in millimetres (before rotation).")
    y: float = Field(description="New lower-left Y coordinate in millimetres (before rotation).")
    width: float = Field(description="New rectangle width in millimetres.")
    height: float = Field(description="New rectangle height in millimetres.")
    rotation_deg: float = Field(description="Rotation around the rectangle centre, in degrees.")
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchEditTriangleResult(BaseModel):
    """Result of sketch_edit_triangle."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the triangle was edited in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the edited triangle."
    )
    vertices: list[dict[str, float]] = Field(
        description="Three ordered vertices as [{x, y}, {x, y}, {x, y}] in millimetres."
    )
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchEditRegularPolygonResult(BaseModel):
    """Result of sketch_edit_regular_polygon."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the regular polygon was edited in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the edited regular polygon."
    )
    center_x: float = Field(description="New centre X coordinate in millimetres.")
    center_y: float = Field(description="New centre Y coordinate in millimetres.")
    radius: float = Field(description="New circumradius in millimetres (must be positive).")
    sides: int = Field(description="Number of sides of the regular polygon.")
    rotation_deg: float = Field(description="Rotation of the first vertex counter-clockwise from +X, in degrees.")
    vertices: list[dict[str, float]] = Field(
        description="Ordered vertices as [{x, y}, ...] in millimetres, on the circumcircle."
    )
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchEditPolygonResult(BaseModel):
    """Result of sketch_edit_polygon."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the polygon was edited in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the edited polygon."
    )
    vertices: list[dict[str, float]] = Field(
        description="Ordered vertices as [{x, y}, ...] in millimetres."
    )
    geometry_count: int = Field(description="Number of geometries in the sketch after editing.")
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )


class SketchPadResult(BaseModel):
    """Result of sketch_pad."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch used as the Pad profile.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Pad.")
    pad_name: str = Field(description="Name of the created PartDesign::Pad.")
    profile_name: str = Field(description="Name of the sketch or wire subelement used as the profile.")
    length: float = Field(description="Extrusion length in millimetres.")
    reversed: bool = Field(description="Whether the extrusion direction is reversed.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchPocketResult(BaseModel):
    """Result of sketch_pocket."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch used as the Pocket profile.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Pocket.")
    pocket_name: str = Field(description="Name of the created PartDesign::Pocket.")
    profile_name: str = Field(description="Name of the sketch or wire subelement used as the profile.")
    length: float = Field(description="Cut depth in millimetres.")
    reversed: bool = Field(description="Whether the cut direction is reversed.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchRevolutionResult(BaseModel):
    """Result of sketch_revolution."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch used as the Revolution profile.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Revolution.")
    revolution_name: str = Field(description="Name of the created PartDesign::Revolution.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    axis: str = Field(description="Revolution axis ('X_Axis', 'Y_Axis', or 'Z_Axis').")
    angle: float = Field(description="Revolution angle in degrees.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchGrooveParams(BaseModel):
    """Parameters for creating a PartDesign::Groove from an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch and Body.")
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Groove profile.")
    axis: str = Field(
        default="Z_Axis", description="Groove axis: one of 'X_Axis', 'Y_Axis', 'Z_Axis' (principal origin axes)."
    )
    angle: float = Field(
        default=360.0, description="Groove angle in degrees (must be positive, maximum 360)."
    )
    groove_name: str = Field(default="Groove", description="Name for the new PartDesign::Groove object.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the sketch.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchGrooveResult(BaseModel):
    """Result of sketch_groove."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch used as the Groove profile.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Groove.")
    groove_name: str = Field(description="Name of the created PartDesign::Groove.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    axis: str = Field(description="Groove axis ('X_Axis', 'Y_Axis', or 'Z_Axis').")
    angle: float = Field(description="Groove angle in degrees.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchAdditivePipeParams(BaseModel):
    """Parameters for creating a PartDesign::AdditivePipe from an existing sketch and spine."""

    document_id: str = Field(description="Existing document containing the Body, sketch, and spine.")
    body_name: str = Field(
        default="Body", description="Name of the PartDesign::Body that owns the sketch and will own the Pipe."
    )
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Pipe profile.")
    spine_object_name: str = Field(
        description="Name of the existing object holding the spine wire (e.g. a Part::Feature whose Shape is a Wire)."
    )
    spine_subname: Optional[str] = Field(
        default=None,
        description="Optional edge subname (e.g. 'Edge1') scoping the spine reference to a single edge."
    )
    pipe_name: str = Field(default="AdditivePipe", description="Name for the new PartDesign::AdditivePipe object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAdditivePipeResult(BaseModel):
    """Result of sketch_additive_pipe."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Pipe.")
    pipe_name: str = Field(description="Name of the created PartDesign::AdditivePipe.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    spine_object_name: str = Field(description="Name of the object used as the spine.")
    spine_subname: Optional[str] = Field(
        default=None, description="Edge subname used to scope the spine reference, if any."
    )
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchSubtractivePipeParams(BaseModel):
    """Parameters for creating a PartDesign::SubtractivePipe from an existing sketch and spine."""

    document_id: str = Field(description="Existing document containing the Body, sketch, and spine.")
    body_name: str = Field(
        default="Body", description="Name of the PartDesign::Body that owns the sketch and will own the Pipe."
    )
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Pipe profile.")
    spine_object_name: str = Field(
        description="Name of the existing object holding the spine wire (e.g. a Part::Feature whose Shape is a Wire)."
    )
    spine_subname: Optional[str] = Field(
        default=None,
        description="Optional edge subname (e.g. 'Edge1') scoping the spine reference to a single edge."
    )
    pipe_name: str = Field(default="SubtractivePipe", description="Name for the new PartDesign::SubtractivePipe object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchSubtractivePipeResult(BaseModel):
    """Result of sketch_subtractive_pipe."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Pipe.")
    pipe_name: str = Field(description="Name of the created PartDesign::SubtractivePipe.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    spine_object_name: str = Field(description="Name of the object used as the spine.")
    spine_subname: Optional[str] = Field(
        default=None, description="Edge subname used to scope the spine reference, if any."
    )
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchHelixParams(BaseModel):
    """Parameters for creating a native PartDesign::AdditiveHelix or SubtractiveHelix.

    The profile sketch determines the radial location of the helix; the reference
    axis defines the screw axis.  Exactly two of pitch, height and turns must be
    provided (the third is derived by the kernel).
    """

    document_id: str = Field(description="Existing document containing the Body and sketch.")
    body_name: str = Field(
        default="Body",
        description="Name of the PartDesign::Body that owns the sketch and will own the Helix.",
    )
    sketch_name: str = Field(
        description="Name of the Sketcher::SketchObject to use as the Helix profile."
    )
    feature_name: str = Field(
        default="AdditiveHelix", description="Name for the new PartDesign::Helix object."
    )
    operation: str = Field(
        default="additive",
        description="'additive' creates PartDesign::AdditiveHelix; 'subtractive' creates PartDesign::SubtractiveHelix.",
    )
    reference_axis: Optional[str] = Field(
        default=None,
        description="Optional explicit axis reference as '<object>.<subelement>' "
        "(e.g. 'Body.Origin.Z_Axis' or 'Body.Origin.X_Axis'). When omitted, the "
        "Body's principal Z axis is used.",
    )
    pitch: Optional[float] = Field(
        default=None, description="Axial advance per turn in millimetres."
    )
    height: Optional[float] = Field(
        default=None, description="Total helix height in millimetres."
    )
    turns: Optional[float] = Field(
        default=None, description="Number of helix turns (positive fractional allowed)."
    )
    handedness: str = Field(
        default="right", description="'right' or 'left' helix handedness."
    )
    reversed: bool = Field(
        default=False, description="Whether to reverse the helix direction."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchHelixResult(BaseModel):
    """Result of sketch_helix."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Helix.")
    feature_name: str = Field(description="Name of the created PartDesign::Helix.")
    feature_type: str = Field(description="FreeCAD TypeId of the created feature.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    reference_axis: Optional[str] = Field(
        default=None, description="Axis reference used for the helix, if any."
    )
    pitch: Optional[float] = Field(default=None, description="Effective pitch in millimetres.")
    height: Optional[float] = Field(default=None, description="Effective height in millimetres.")
    turns: Optional[float] = Field(default=None, description="Effective number of turns.")
    handedness: str = Field(description="Helix handedness.")
    reversed: bool = Field(description="Whether the helix direction is reversed.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchAdditiveLoftParams(BaseModel):
    """Parameters for creating a PartDesign::AdditiveLoft from an existing sketch profile and sections."""

    document_id: str = Field(description="Existing document containing the Body, sketch, and sections.")
    body_name: str = Field(
        default="Body", description="Name of the PartDesign::Body that owns the sketch and will own the Loft."
    )
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Loft profile.")
    section_names: list[str] = Field(
        description="Names of existing Sketcher::SketchObjects to use as the Loft sections."
    )
    loft_name: str = Field(default="Loft", description="Name for the new PartDesign::AdditiveLoft object.")
    ruled: bool = Field(default=False, description="Whether the Loft uses ruled surfaces between sections.")
    closed: bool = Field(default=False, description="Whether the Loft closes into a closed solid.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAdditiveLoftResult(BaseModel):
    """Result of sketch_additive_loft."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Loft.")
    loft_name: str = Field(description="Name of the created PartDesign::AdditiveLoft.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    section_names: list[str] = Field(description="Names of the sketches used as the sections.")
    ruled: bool = Field(description="Whether ruled surfaces were used between sections.")
    closed: bool = Field(description="Whether the Loft closes into a closed solid.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchSubtractiveLoftParams(BaseModel):
    """Parameters for creating a PartDesign::SubtractiveLoft from an existing sketch profile and sections."""

    document_id: str = Field(description="Existing document containing the Body, sketch, and sections.")
    body_name: str = Field(
        default="Body", description="Name of the PartDesign::Body that owns the sketch and will own the Loft."
    )
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Loft profile.")
    section_names: list[str] = Field(
        description="Names of existing Sketcher::SketchObjects to use as the Loft sections."
    )
    loft_name: str = Field(
        default="SubtractiveLoft", description="Name for the new PartDesign::SubtractiveLoft object."
    )
    ruled: bool = Field(default=False, description="Whether the Loft uses ruled surfaces between sections.")
    closed: bool = Field(default=False, description="Whether the Loft closes into a closed solid.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchSubtractiveLoftResult(BaseModel):
    """Result of sketch_subtractive_loft."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Loft.")
    loft_name: str = Field(description="Name of the created PartDesign::SubtractiveLoft.")
    profile_name: str = Field(description="Name of the sketch used as the profile.")
    section_names: list[str] = Field(description="Names of the sketches used as the sections.")
    ruled: bool = Field(description="Whether ruled surfaces were used between sections.")
    closed: bool = Field(description="Whether the Loft closes into a closed solid.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class SketchHoleParams(BaseModel):
    """Parameters for creating a PartDesign::Hole from an existing sketch profile and base face."""

    document_id: str = Field(description="Existing document containing the Body, sketch, and base face.")
    body_name: str = Field(
        default="Body", description="Name of the PartDesign::Body that owns the sketch and will own the Hole."
    )
    sketch_name: str = Field(
        description="Name of the Sketcher::SketchObject used as the Hole profile (must contain a circle). Must be attached to target face via sketch_attach_support."
    )
    base_object_name: str = Field(
        description="Name of the object providing the base face (e.g. a PartDesign feature like Pad)."
    )
    base_subname: str = Field(
        description="Name of the base face subelement, e.g. 'Face1'. The hole is drilled into this face."
    )
    diameter: float = Field(
        description="Hole diameter in millimetres (must be positive)."
    )
    depth: float = Field(
        description="Hole depth in millimetres (must be positive)."
    )
    hole_name: str = Field(default="Hole", description="Name for the new PartDesign::Hole object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchHoleResult(BaseModel):
    """Result of sketch_hole."""

    document_id: str = Field(description="Validated document identifier.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Hole.")
    hole_name: str = Field(description="Name of the created PartDesign::Hole.")
    profile_name: str = Field(description="Name of the sketch used as the Hole profile.")
    base_object_name: str = Field(description="Name of the base object containing the drilled face.")
    base_subname: str = Field(description="Name of the base face subelement (e.g. 'Face1').")
    diameter: float = Field(description="Hole diameter in millimetres.")
    depth: float = Field(description="Hole depth in millimetres.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )
    """Result of partdesign_fillet."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was filleted.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Fillet.")
    fillet_name: str = Field(description="Name of the created PartDesign::Fillet.")
    base_feature: str = Field(description="Name of the feature used as the Fillet base.")
    edge_indices: list[int] = Field(description="1-based edge indices that were filleted.")
    radius: float = Field(description="Fillet radius in millimetres.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class PartDesignChamferResult(BaseModel):
    """Result of partdesign_chamfer."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was chamfered.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Chamfer.")
    chamfer_name: str = Field(description="Name of the created PartDesign::Chamfer.")
    base_feature: str = Field(description="Name of the feature used as the Chamfer base.")
    edge_indices: list[int] = Field(description="1-based edge indices that were chamfered.")
    size: float = Field(description="Chamfer size in millimetres.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class PartDesignFilletResult(BaseModel):
    """Result of partdesign_fillet."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was filleted.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Fillet.")
    fillet_name: str = Field(description="Name of the created PartDesign::Fillet.")
    base_feature: str = Field(description="Name of the feature used as the Fillet base.")
    edge_indices: list[int] = Field(description="1-based edge indices that were filleted.")
    radius: float = Field(description="Fillet radius in millimetres.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class PartDesignLinearPatternResult(BaseModel):
    """Result of partdesign_linear_pattern."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was patterned.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the LinearPattern.")
    linear_pattern_name: str = Field(description="Name of the created PartDesign::LinearPattern.")
    base_feature: str = Field(description="Name of the feature used as the LinearPattern base.")
    direction: str = Field(description="Principal axis direction: 'X_Axis', 'Y_Axis', or 'Z_Axis'.")
    direction_edge_index: int = Field(description="1-based edge index used for the pattern direction.")
    length: float = Field(description="Pattern length in millimetres.")
    occurrences: int = Field(description="Number of pattern occurrences.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class PartDesignPolarPatternResult(BaseModel):
    """Result of partdesign_polar_pattern."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was patterned.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the PolarPattern.")
    polar_pattern_name: str = Field(description="Name of the created PartDesign::PolarPattern.")
    base_feature: str = Field(description="Name of the feature used as the PolarPattern base.")
    axis: str = Field(description="Principal axis: 'X_Axis', 'Y_Axis', or 'Z_Axis'.")
    axis_reference: Optional[str] = Field(
        default=None, description="Resolved explicit axis reference, if provided."
    )
    axis_edge_index: int = Field(description="1-based edge index used for the pattern axis.")
    angle: float = Field(description="Pattern angle in degrees (0 < angle <= 360).")
    occurrences: int = Field(description="Number of pattern occurrences.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class PartDesignMirroredResult(BaseModel):
    """Result of partdesign_mirrored."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was mirrored.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Mirrored.")
    mirrored_name: str = Field(description="Name of the created PartDesign::Mirrored.")
    base_feature: str = Field(description="Name of the feature used as the Mirrored base.")
    plane: str = Field(description="Mirror plane: 'XY_Plane', 'XZ_Plane', or 'YZ_Plane'.")
    mirror_face_index: int = Field(description="1-based face index used for the mirror plane.")
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


class PartDesignThicknessResult(BaseModel):
    """Result of partdesign_thickness."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the solid feature that was thickened.")
    body_name: str = Field(description="Name of the PartDesign::Body containing the Thickness.")
    thickness_name: str = Field(description="Name of the created PartDesign::Thickness.")
    base_feature: str = Field(description="Name of the feature used as the Thickness base.")
    thickness_value: float = Field(description="Wall thickness in millimetres.")
    direction: str = Field(description="Offset direction: 'inward' or 'outward'.")
    mode: str = Field(description="Thickness mode: 'Skin' (only mode supported by FreeCAD 1.1.4).")
    base: Optional[str] = Field(
        default=None,
        description="Native Base LinkSub reference, e.g. '(Pad, [Face6])', when faces are removed."
    )
    removed_faces: list[int] = Field(
        default=[],
        description="1-based face indices removed/opened by the Thickness feature."
    )
    base_volume: Optional[float] = Field(
        default=None, description="Volume of the base feature before thickness, in mm^3."
    )
    volume_reduction: Optional[float] = Field(
        default=None, description="Volume removed by the Thickness operation, in mm^3."
    )
    volume: Optional[float] = Field(
        default=None, description="Volume of the resulting solid in cubic millimetres, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, if available."
    )
    solids_count: int = Field(description="Number of solids in the resulting shape.")
    meta_before: dict[str, Any] = Field(
        description="Document metadata snapshot before the operation."
    )


# ---------------------------------------------------------------------------
# M16 — Topology References and Shape Robustness output schemas
# ---------------------------------------------------------------------------


class ShapeDiagnosticsResult(BaseModel):
    """Result of shape_diagnostics (M16.1)."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the inspected object.")
    type: str = Field(description="FreeCAD TypeId of the object.")
    has_shape: bool = Field(description="Whether the object has a Shape attribute.")
    is_null: Optional[bool] = Field(
        default=None, description="Whether the shape is null (empty)."
    )
    is_valid: Optional[bool] = Field(
        default=None, description="Whether the shape is valid (guarded against OCCError)."
    )
    shape_type: Optional[str] = Field(
        default=None, description="Shape.ShapeType (e.g. 'Solid', 'Compound')."
    )
    solid_count: int = Field(description="Number of solids in the shape.")
    face_count: int = Field(description="Number of faces in the shape.")
    edge_count: int = Field(description="Number of edges in the shape.")
    vertex_count: int = Field(description="Number of vertexes in the shape.")
    per_solid: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Per-solid validity, volume, and topology counts.",
    )


class TopologyInspectionResult(BaseModel):
    """Result of topology_inspection (M16.2)."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the inspected object.")
    type: str = Field(description="FreeCAD TypeId of the object.")
    has_shape: bool = Field(description="Whether the object has a Shape attribute.")
    solid_count: int = Field(description="Number of solids in the shape.")
    face_count: int = Field(description="Number of faces in the shape.")
    edge_count: int = Field(description="Number of edges in the shape.")
    vertex_count: int = Field(description="Number of vertexes in the shape.")
    wire_length: Optional[float] = Field(default=None, description="Total length of a Wire shape in millimetres.")
    edges: Optional[list[dict[str, Any]]] = Field(default=None, description="Per-edge summary for Wire shapes.")
    samples: Optional[list[dict[str, Any]]] = Field(default=None, description="Sampled points and tangents.")
    sampling: Optional[dict[str, Any]] = Field(default=None, description="Sampling domain and units.")
    section: Optional[dict[str, Any]] = Field(default=None, description="Planar section result.")
    subelement: Optional[dict[str, Any]] = Field(
        default=None, description="Inspected subelement metadata, if requested."
    )
    subelement_error: Optional[str] = Field(
        default=None, description="Error message if subelement inspection failed."
    )


class ReferenceValidationResult(BaseModel):
    """Result of reference_validation (M16.3)."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the inspected object.")
    type: str = Field(description="FreeCAD TypeId of the object.")
    has_shape: bool = Field(description="Whether the object has a Shape attribute.")
    reference: str = Field(description="The requested subelement reference (e.g. 'Face1' or '0').")
    exists: bool = Field(description="Whether the subelement currently exists on the shape.")
    kind: Optional[str] = Field(
        default=None, description="Subelement kind: 'face', 'edge', 'vertex', 'solid'."
    )
    index: Optional[int] = Field(
        default=None, description="Zero-based index, if resolved from an integer reference."
    )
    name: Optional[str] = Field(
        default=None, description="Resolved 1-based name (e.g. 'Face1'), if applicable."
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Per-subelement metadata (surface/area/center for faces, curve/length for edges, etc.)."
    )
    warning: str = Field(
        description=(
            "FaceN/EdgeN names are positional and can change meaning after topology "
            "modifications (fuse, cut, dimension change).  This operation does not "
            "claim persistent identity or stable references."
        )
    )


class RemoveSplitterResult(BaseModel):
    """Result of remove_splitter (M16.4)."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the source object.")
    result_name: str = Field(description="Name of the new result object holding the refined shape.")
    type: str = Field(description="FreeCAD TypeId of the result object ('Part::Feature').")
    before: dict[str, Any] = Field(
        description="Before-state: is_valid, solid_count, face_count, edge_count, vertex_count."
    )
    after: dict[str, Any] = Field(
        description="After-state: is_valid, solid_count, face_count, edge_count, vertex_count."
    )
    volume: Optional[float] = Field(
        default=None, description="Volume of the refined shape in mm^3, if available."
    )
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the refined shape, if available."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the operation."
    )


class ShapeToShapeResult(BaseModel):
    """Result of shape_to_shape: read-only comparison of two shapes.

    Units are millimetres (mm) for distance and cubic millimetres (mm^3)
    for volume.  ``reliable`` is False when either shape is missing, null,
    or invalid, or when a native geometric operation raised an exception.
    """

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the first object compared.")
    second_object_name: str = Field(description="Name of the second object compared.")

    object1_has_shape: bool = Field(description="Whether the first object has a Shape attribute.")
    object1_is_null: Optional[bool] = Field(
        default=None, description="Whether the first object's shape is null (empty)."
    )
    object1_is_valid: Optional[bool] = Field(
        default=None, description="Whether the first object's shape is valid."
    )
    object2_has_shape: bool = Field(description="Whether the second object has a Shape attribute.")
    object2_is_null: Optional[bool] = Field(
        default=None, description="Whether the second object's shape is null (empty)."
    )
    object2_is_valid: Optional[bool] = Field(
        default=None, description="Whether the second object's shape is valid."
    )

    intersects: Optional[bool] = Field(
        default=None,
        description=(
            "Whether the two shapes intersect with positive volume. "
            "Touching/contact (zero-volume) is reported separately via ``touching``."
        ),
    )
    intersection_volume_mm3: Optional[float] = Field(
        default=None,
        description="Common/intersection volume in cubic millimetres, when positive."
    )
    touching: Optional[bool] = Field(
        default=None,
        description=(
            "Whether the shapes touch (contact with zero volume) but do not "
            "overlap.  Distinct from a positive-volume intersection."
        ),
    )
    min_distance_mm: Optional[float] = Field(
        default=None, description="Minimum distance between the shapes in millimetres."
    )
    reliable: bool = Field(
        description=(
            "Whether the geometric comparison is reliable. False when a shape "
            "is missing/null/invalid or a native operation failed."
        )
    )
    unavailable_reason: Optional[str] = Field(
        default=None,
        description=(
            "Human-readable reason the comparison is unavailable, when reliable is False."
        ),
    )


# ---------------------------------------------------------------------------
# Input schemas (per-operation) — minimal fields; validation is done manually
# in the tool handlers because Pydantic V2-style @validator is not guaranteed.
# ---------------------------------------------------------------------------


class ShapeDiagnosticsParams(BaseModel):
    """Parameters for shape_diagnostics (M16.1)."""

    document_id: str = Field(description="Existing document containing the object.")
    object_name: str = Field(description="Name of the object whose shape to diagnose.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class TopologyInspectionParams(BaseModel):
    """Parameters for topology_inspection (M16.2)."""

    document_id: str = Field(description="Existing document containing the object.")
    object_name: str = Field(description="Name of the object whose shape to inspect.")
    subelement_index: Optional[int] = Field(
        default=None, description="Zero-based subelement index (face/edge/vertex/solid). Takes priority over subelement_name."
    )
    subelement_name: Optional[str] = Field(
        default=None, description="Named subelement reference (e.g. 'Face1', 'Edge1')."
    )
    sample_count: int = Field(
        default=0, ge=0, le=129, description="Samples per edge, uniformly spaced in native curve parameter. 0 disables extended inspection."
    )
    sample_edge_index: Optional[int] = Field(
        default=None, ge=0, description="Zero-based index in Shape.Edges. Omit for ordered traversal of a Wire or inspection of an Edge."
    )
    section_origin: Optional[list[float]] = Field(default=None, description="Plane origin [x,y,z] in mm.")
    section_half_plane: bool = Field(default=False, description="Keep only the nonnegative local reference coordinate.")
    section_normal: Optional[list[float]] = Field(default=None, description="Plane normal [x,y,z].")
    section_reference: Optional[list[float]] = Field(default=None, description="In-plane reference direction [x,y,z].")
    section_sample_count: int = Field(default=0, ge=0, le=129, description="Samples per section curve. 0 disables.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ReferenceValidationParams(BaseModel):
    """Parameters for reference_validation (M16.3)."""

    document_id: str = Field(description="Existing document containing the object.")
    object_name: str = Field(description="Name of the object whose shape to validate against.")
    subelement_reference: str = Field(
        description="Subelement reference to validate: a name (e.g. 'Face1') or zero-based integer index."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class RemoveSplitterParams(BaseModel):
    """Parameters for remove_splitter (M16.4)."""

    document_id: str = Field(description="Existing document containing the object.")
    object_name: str = Field(description="Name of the object whose shape to refine.")
    result_name: str = Field(default="SplitterRemoved", description="Name for the new result object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ShapeToShapeParams(BaseModel):
    """Parameters for shape_to_shape: read-only comparison of two shapes."""

    document_id: str = Field(description="Existing document containing both objects.")
    object_name: str = Field(description="Name of the first object to compare.")
    second_object_name: str = Field(description="Name of the second object to compare.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblyCreateParams(BaseModel):
    """Parameters for assembly_create (M17)."""

    document_id: str = Field(description="Document to create the assembly in.")
    assembly_name: str = Field(default="Assembly", description="Name for the new Assembly::AssemblyObject.")
    joint_group_name: str = Field(default="Joints", description="Name for the Assembly::JointGroup child.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblyCreateResult(BaseModel):
    """Result of assembly_create (M17)."""

    document_id: str = Field(description="Validated document identifier.")
    assembly_name: str = Field(description="Name of the new Assembly::AssemblyObject.")
    joint_group_name: str = Field(description="Name of the Assembly::JointGroup child.")
    type: str = Field(description="FreeCAD TypeId, 'Assembly::AssemblyObject'.")
    solver_type: str = Field(description="Native solver type, always 'Assembly' when solvable.")
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the assembly was created."
    )


class AssemblyAddComponentParams(BaseModel):
    """Parameters for assembly_add_component (M17)."""

    document_id: str = Field(description="Existing document containing the assembly and target object.")
    assembly_name: str = Field(description="Name of the Assembly::AssemblyObject.")
    object_name: str = Field(description="Name of the existing object to link into the assembly.")
    component_name: str = Field(default="Component1", description="Name for the new App::Link component.")
    x: float = Field(default=0.0, description="Component placement X in millimetres.")
    y: float = Field(default=0.0, description="Component placement Y in millimetres.")
    z: float = Field(default=0.0, description="Component placement Z in millimetres.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblyAddComponentResult(BaseModel):
    """Result of assembly_add_component (M17)."""

    document_id: str = Field(description="Validated document identifier.")
    assembly_name: str = Field(description="Name of the assembly.")
    component_name: str = Field(description="Name of the new App::Link component.")
    object_name: str = Field(description="Name of the linked (original) object.")
    type: str = Field(description="FreeCAD TypeId of the component, 'App::Link'.")
    placement: Optional[dict[str, Any]] = Field(
        default=None, description="Component placement after recompute (base XYZ and rotation)."
    )
    target_volume_before: Optional[float] = Field(
        default=None, description="Volume of the linked object before component creation (mm^3)."
    )
    target_volume_after: Optional[float] = Field(
        default=None, description="Volume of the linked object after recompute (mm^3); unchanged proves the original was not modified."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the component was added."
    )


class AssemblyCreateJointParams(BaseModel):
    """Parameters for assembly_create_joint (M17)."""

    document_id: str = Field(description="Existing document containing the assembly and components.")
    assembly_name: str = Field(description="Name of the Assembly::AssemblyObject.")
    joint_name: str = Field(description="Name for the new joint object.")
    joint_type: str = Field(description="Joint type: 'Fixed' or 'Revolute' (the only verified types).")
    component1: str = Field(description="Name of the first component (App::Link or part).")
    refs1: list[str] = Field(description="Subelement names on component1's original geometry (e.g. ['Face6', 'Vertex7']).")
    component2: str = Field(description="Name of the second component.")
    refs2: list[str] = Field(description="Subelement names on component2's original geometry.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblyCreateJointResult(BaseModel):
    """Result of assembly_create_joint (M17)."""

    document_id: str = Field(description="Validated document identifier.")
    assembly_name: str = Field(description="Name of the assembly.")
    joint_name: str = Field(description="Name of the new joint object.")
    joint_type: str = Field(description="Requested joint type ('Fixed' or 'Revolute').")
    joint_type_actual: str = Field(description="Native JointType property after creation.")
    component1: str = Field(description="Name of the first component.")
    refs1: list[str] = Field(description="Subelement names used on component1.")
    component2: str = Field(description="Name of the second component.")
    refs2: list[str] = Field(description="Subelement names used on component2.")
    component1_placement_before: Optional[dict[str, Any]] = Field(
        default=None, description="Component1 placement before setJointConnectors."
    )
    component2_placement_before: Optional[dict[str, Any]] = Field(
        default=None, description="Component2 placement before setJointConnectors."
    )
    component1_placement_after: Optional[dict[str, Any]] = Field(
        default=None, description="Component1 placement after setJointConnectors and recompute (may differ: preSolve repositions components)."
    )
    component2_placement_after: Optional[dict[str, Any]] = Field(
        default=None, description="Component2 placement after setJointConnectors and recompute."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the joint was created."
    )


class AssemblyGroundComponentParams(BaseModel):
    """Parameters for assembly_ground_component (M17)."""

    document_id: str = Field(description="Existing document containing the assembly and component.")
    assembly_name: str = Field(description="Name of the Assembly::AssemblyObject.")
    component_name: str = Field(description="Name of the component to ground.")
    ground_name: str = Field(default="GroundedJoint1", description="Name for the new GroundedJoint object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblyGroundComponentResult(BaseModel):
    """Result of assembly_ground_component (M17)."""

    document_id: str = Field(description="Validated document identifier.")
    assembly_name: str = Field(description="Name of the assembly.")
    ground_name: str = Field(description="Name of the new GroundedJoint object.")
    component_name: str = Field(description="Name of the grounded component.")
    type: str = Field(description="FreeCAD TypeId of the grounded joint object ('App::FeaturePython').")
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the grounding was added."
    )


class AssemblySolveParams(BaseModel):
    """Parameters for assembly_solve (M17)."""

    document_id: str = Field(description="Existing document containing the assembly.")
    assembly_name: str = Field(description="Name of the Assembly::AssemblyObject to solve.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblySolveResult(BaseModel):
    """Result of assembly_solve (M17)."""

    document_id: str = Field(description="Validated document identifier.")
    assembly_name: str = Field(description="Name of the solved assembly.")
    solve_status: int = Field(description="Native assembly.solve() return value (0 = success).")
    solved: bool = Field(description="True when solve_status == 0.")
    components: list[dict[str, Any]] = Field(
        description="Per-component state after solve (name, type, placement, connected, volume)."
    )
    joints: list[dict[str, Any]] = Field(description="Regular joints in the assembly's JointGroup.")
    grounded_joints: list[dict[str, Any]] = Field(description="Grounded joints in the assembly's JointGroup.")


class AssemblyInspectParams(BaseModel):
    """Parameters for assembly_inspect (M17)."""

    document_id: str = Field(description="Existing document containing the assembly.")
    assembly_name: str = Field(description="Name of the Assembly::AssemblyObject to inspect.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class AssemblyInspectResult(BaseModel):
    """Result of assembly_inspect (M17)."""

    document_id: str = Field(description="Validated document identifier.")
    assembly_name: str = Field(description="Name of the inspected assembly.")
    type: str = Field(description="FreeCAD TypeId, 'Assembly::AssemblyObject'.")
    solver_type: str = Field(description="Native solver type, always 'Assembly' when solvable.")
    joint_group_name: Optional[str] = Field(
        default=None, description="Name of the assembly's JointGroup child, when present."
    )
    component_count: int = Field(description="Number of components in the assembly.")
    joint_count: int = Field(description="Number of regular joints in the JointGroup.")
    grounded_joint_count: int = Field(description="Number of grounded joints in the JointGroup.")
    components: list[dict[str, Any]] = Field(description="Per-component details.")
    joints: list[dict[str, Any]] = Field(description="Per-joint details (JointType, references).")
    grounded_joints: list[dict[str, Any]] = Field(description="Per-grounded-joint details (ObjectToGround).")


class CustomPropertyAddParams(BaseModel):
    document_id: str = Field(description="Document containing the object.")
    object_name: str = Field(description="Name of the existing object.")
    property_name: str = Field(description="Name for the new custom property.")
    property_type: str = Field(description="Supported App::Property* type.")
    value: Optional[Any] = Field(default=None, description="Initial value.")
    group: str = Field(default="Custom", description="Property group.")
    documentation: str = Field(default="", description="Documentation string.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class CustomPropertyAddResult(BaseModel):
    object_name: str
    property_name: str
    property_type: str
    value: Optional[Any] = None
    revision: Optional[int] = None


class CustomPropertyGetParams(BaseModel):
    document_id: str = Field(description="Document containing the object.")
    object_name: str = Field(description="Name of the existing object.")
    property_name: str = Field(default="", description="Property name; empty returns all.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class CustomPropertyGetResult(BaseModel):
    object_name: str
    property_name: Optional[str] = None
    property_type: Optional[str] = None
    value: Optional[Any] = None
    properties: Optional[dict[str, Any]] = None


class CustomPropertySetParams(BaseModel):
    document_id: str = Field(description="Document containing the object.")
    object_name: str = Field(description="Name of the existing object.")
    property_name: str = Field(description="Name of the existing custom property.")
    value: Any = Field(description="New value.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class CustomPropertySetResult(BaseModel):
    object_name: str
    property_name: str
    value: Optional[Any] = None
    revision: Optional[int] = None


class SpreadsheetCreateParams(BaseModel):
    document_id: str = Field(description="Document to create the spreadsheet in.")
    object_name: str = Field(default="Spreadsheet", description="Name for the Spreadsheet::Sheet.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class SpreadsheetCreateResult(BaseModel):
    object_name: str
    revision: Optional[int] = None


class SpreadsheetGetCellParams(BaseModel):
    document_id: str = Field(description="Document containing the spreadsheet.")
    object_name: str = Field(description="Name of the Spreadsheet::Sheet.")
    cell: str = Field(description="Cell reference (e.g. A1).")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class SpreadsheetGetCellResult(BaseModel):
    object_name: str
    cell: str
    value: Optional[str] = None


class SpreadsheetSetCellParams(BaseModel):
    document_id: str = Field(description="Document containing the spreadsheet.")
    object_name: str = Field(description="Name of the Spreadsheet::Sheet.")
    cell: str = Field(description="Cell reference (e.g. A1).")
    value: Any = Field(description="Value or formula to write.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class SpreadsheetSetCellResult(BaseModel):
    object_name: str
    cell: str
    value: Optional[str] = None
    revision: Optional[int] = None


class ExpressionSetParams(BaseModel):
    document_id: str = Field(description="Document containing the object.")
    object_name: str = Field(description="Name of the target object.")
    property_name: str = Field(description="Property to set expression on.")
    expression: Optional[str] = Field(default=None, description="Expression string, or None to remove.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ExpressionSetResult(BaseModel):
    object_name: str
    property_name: str
    expression: Optional[str] = None
    value: Optional[str] = None
    revision: Optional[int] = None


class ExpressionInspectParams(BaseModel):
    document_id: str = Field(description="Document containing the object.")
    object_name: str = Field(description="Name of the target object.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ExpressionInspectResult(BaseModel):
    object_name: str
    expressions: List[dict] = Field(default_factory=list)


class ComponentLibraryRegisterParams(BaseModel):
    document_id: str = Field(description="Source document.")
    object_name: str = Field(description="Source object.")
    template_id: str = Field(description="Stable template id.")
    template_name: Optional[str] = Field(default=None, description="Display name.")
    material_metadata: Optional[dict] = Field(default=None, description="Optional material metadata.")
    interface_contracts: Optional[List[dict]] = Field(default=None, description="Optional interface contracts.")
    standard_id: Optional[str] = Field(default=None, description="Optional standard identifier.")
    part_number: Optional[str] = Field(default=None, description="Optional part number.")
    units: Optional[str] = Field(default=None, description="Optional units.")
    license: Optional[str] = Field(default=None, description="Optional license.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ComponentLibraryRegisterResult(BaseModel):
    template_id: str
    template_name: Optional[str] = None
    source_document_id: Optional[str] = None
    source_object_name: Optional[str] = None
    schema_version: Optional[int] = None
    registered_at: Optional[str] = None
    material_metadata: Optional[dict] = None
    interface_contracts: Optional[List[dict]] = None
    standard_id: Optional[str] = None
    part_number: Optional[str] = None
    units: Optional[str] = None
    license: Optional[str] = None


class ComponentLibraryListParams(BaseModel):
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ComponentLibraryListResult(BaseModel):
    entries: List[dict] = Field(default_factory=list)


class ComponentLibraryLookupParams(BaseModel):
    template_id: str = Field(description="Template id to look up.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ComponentLibraryLookupResult(BaseModel):
    template_id: str
    template_name: Optional[str] = None
    source_document_id: Optional[str] = None
    source_object_name: Optional[str] = None
    schema_version: Optional[int] = None
    registered_at: Optional[str] = None
    material_metadata: Optional[dict] = None
    interface_contracts: Optional[List[dict]] = None
    standard_id: Optional[str] = None
    part_number: Optional[str] = None
    units: Optional[str] = None
    license: Optional[str] = None


class CreateDocumentParams(BaseModel):
    """Parameters for creating a new document."""

    document_id: str = Field(
        description="User-chosen identifier; validated/sanitized to a safe filename."
    )
    workspace: Optional[str] = Field(
        default=None,
        description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace.",
    )


class CreateBoxParams(BaseModel):
    """Parameters for creating a Part::Box."""

    document_id: str = Field(description="Existing document to add the box to.")
    object_name: str = Field(default="Box1", description="Name for the new Box object.")
    length: float = Field(default=10.0, description="Length in millimetres.")
    width: float = Field(default=5.0, description="Width in millimetres.")
    height: float = Field(default=3.0, description="Height in millimetres.")
    x: float = Field(default=0.0, description="X position in millimetres.")
    y: float = Field(default=0.0, description="Y position in millimetres.")
    z: float = Field(default=0.0, description="Z position in millimetres.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class CreateCylinderParams(BaseModel):
    """Parameters for creating a Part::Cylinder."""

    document_id: str = Field(description="Existing document to add the cylinder to.")
    object_name: str = Field(default="Cyl1", description="Name for the new Cylinder object.")
    radius: float = Field(default=2.0, description="Radius in millimetres.")
    height: float = Field(default=7.0, description="Height in millimetres.")
    x: float = Field(default=0.0, description="X position in millimetres.")
    y: float = Field(default=0.0, description="Y position in millimetres.")
    z: float = Field(default=0.0, description="Z position in millimetres.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SetParameterParams(BaseModel):
    """Parameters for setting a whitelisted property on an object."""

    document_id: str = Field(description="Existing document containing the object.")
    object_name: str = Field(description="Name of the object to modify.")
    property_name: str = Field(description="Property to change (whitelisted).")
    value: float = Field(description="New value (positive number in mm).")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SetPlacementParams(BaseModel):
    """Parameters for changing the position of an existing Box or Cylinder."""

    document_id: str = Field(description="Existing document containing the object.")
    object_name: str = Field(description="Name of the Box or Cylinder to move.")
    x: float = Field(description="New X position in millimetres.")
    y: float = Field(description="New Y position in millimetres.")
    z: float = Field(description="New Z position in millimetres.")
    rotation_axis: Optional[list[float]] = Field(
        default=None,
        description=(
            "Rotation axis [x, y, z] used together with rotation_angle_deg "
            "(axis-angle form). Mutually exclusive with rotation_quaternion."
        ),
    )
    rotation_angle_deg: Optional[float] = Field(
        default=None,
        description=(
            "Rotation angle in degrees used together with rotation_axis "
            "(axis-angle form). Mutually exclusive with rotation_quaternion."
        ),
    )
    rotation_quaternion: Optional[list[float]] = Field(
        default=None,
        description=(
            "Rotation as a quaternion [x, y, z, w]. Mutually exclusive with "
            "rotation_axis + rotation_angle_deg."
        ),
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class CreateWireParams(BaseModel):
    """Parameters for creating a standalone Wire (spine) from a list of points."""

    document_id: str = Field(description="Existing document to add the wire to.")
    wire_name: str = Field(default="Wire1", description="Name for the new wire object.")
    points: list[dict[str, Any]] = Field(
        default=[],
        description=(
            "Ordered list of at least 2 {x, y, z} vertex coordinates in "
            "millimetres. Consecutive duplicates (zero-length segments) are "
            "rejected.  Ignored when ``segments`` is provided."
        ),
    )
    closed: bool = Field(
        default=False,
        description=(
            "When true, the last point connects back to the first, forming a "
            "closed loop.  Requires first != last.  Only meaningful with the "
            "``points``-based API."
        ),
    )
    segments: Optional[list["WireSegment"]] = Field(
        default=None,
        description=(
            "Ordered list of wire segments (lines and arcs) used instead of "
            "``points`` when provided.  Segments are assembled in caller order "
            "into a single connected wire.  Each segment must connect to the "
            "next within a geometric tolerance of 1e-6 mm; for closed wires "
            "the final edge must also connect back to the first."
        ),
    )
    helix: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Optional analytical helix snapshot. Incompatible with nonempty points, "
            "segments or closed=true. Requires radius and exactly two "
            "of pitch, height, turns."
        ),
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class WireSegment(BaseModel):
    """A single wire segment: either a straight line or a circular arc."""

    type: str = Field(
        description="Segment type: 'line' or 'arc'."
    )
    start: dict[str, Any] = Field(
        description="Start point {x, y, z} in millimetres."
    )
    end: dict[str, Any] = Field(
        description="End point {x, y, z} in millimetres."
    )
    middle: Optional[dict[str, Any]] = Field(
        default=None,
        description=(
            "Middle point on the arc {x, y, z} in millimetres.  Required for "
            "arc segments; ignored for line segments."
        ),
    )


class GetBodyTipParams(BaseModel):
    """Parameters for reading the Tip of an existing PartDesign::Body."""

    document_id: str = Field(description="Existing document containing the Body.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body whose Tip to read.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SetBodyTipParams(BaseModel):
    """Parameters for changing the Tip of an existing PartDesign::Body."""

    document_id: str = Field(description="Existing document containing the Body.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body whose Tip to set.")
    tip_name: str = Field(
        description="Internal Name of the feature to set as the Body's Tip. Must be a member of the Body's Group."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ReorderBodyFeaturesParams(BaseModel):
    """Parameters for reordering features within a PartDesign::Body's Group."""

    document_id: str = Field(description="Existing document containing the Body.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body whose features to reorder.")
    new_order: list[str] = Field(
        description="Ordered list of internal object names defining the new Body.Group order. Must contain exactly the current Group members."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class CreateSketchParams(BaseModel):
    """Parameters for creating a Sketcher::SketchObject."""

    document_id: str = Field(description="Existing document to add the sketch to.")
    sketch_name: str = Field(default="Sketch", description="Name for the new Sketch object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )
    body_name: Optional[str] = Field(
        default=None, description="Optional existing PartDesign::Body to enroll the new sketch into."
    )
    principal_plane: Optional[str] = Field(
        default=None,
        description="Optional initial sketch plane: 'XY' (default), 'XZ', or 'YZ'. Defaults to XY when omitted."
    )
    local_offset: Optional[list[float]] = Field(
        default=None,
        description="Optional rigid local offset [x, y, z] in millimetres applied to the sketch origin before the plane rotation."
    )


class CreateBodyParams(BaseModel):
    """Parameters for creating a native PartDesign::Body."""

    document_id: str = Field(description="Existing document to add the Body to.")
    body_name: str = Field(default="Body", description="Name for the new PartDesign::Body object.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddRectangleParams(BaseModel):
    """Parameters for adding a rectangle to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the rectangle to.")
    x: float = Field(default=0.0, description="X coordinate of the lower-left corner in millimetres.")
    y: float = Field(default=0.0, description="Y coordinate of the lower-left corner in millimetres.")
    width: float = Field(description="Rectangle width in millimetres (must be positive).")
    height: float = Field(description="Rectangle height in millimetres (must be positive).")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddCircleParams(BaseModel):
    """Parameters for adding a circle to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the circle to.")
    center_x: float = Field(default=0.0, description="X coordinate of the circle centre in millimetres.")
    center_y: float = Field(default=0.0, description="Y coordinate of the circle centre in millimetres.")
    radius: float = Field(description="Circle radius in millimetres (must be positive).")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddTriangleParams(BaseModel):
    """Parameters for adding a triangle to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the triangle to.")
    x1: float = Field(default=0.0, description="X coordinate of the first vertex in millimetres.")
    y1: float = Field(default=0.0, description="Y coordinate of the first vertex in millimetres.")
    x2: float = Field(default=1.0, description="X coordinate of the second vertex in millimetres.")
    y2: float = Field(default=0.0, description="Y coordinate of the second vertex in millimetres.")
    x3: float = Field(default=0.0, description="X coordinate of the third vertex in millimetres.")
    y3: float = Field(default=1.0, description="Y coordinate of the third vertex in millimetres.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddEllipseParams(BaseModel):
    """Parameters for adding an ellipse to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the ellipse to.")
    center_x: float = Field(default=0.0, description="X coordinate of the ellipse centre in millimetres.")
    center_y: float = Field(default=0.0, description="Y coordinate of the ellipse centre in millimetres.")
    major_radius: float = Field(description="Major radius of the ellipse in millimetres (must be positive).")
    minor_radius: float = Field(description="Minor radius of the ellipse in millimetres (must be positive).")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddRegularPolygonParams(BaseModel):
    """Parameters for adding a regular polygon to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the polygon to.")
    center_x: float = Field(default=0.0, description="X coordinate of the polygon centre in millimetres.")
    center_y: float = Field(default=0.0, description="Y coordinate of the polygon centre in millimetres.")
    radius: float = Field(description="Circumradius of the regular polygon in millimetres (must be positive).")
    sides: int = Field(description="Number of sides (must be between 3 and MAX_POLYGON_SIDES).")
    rotation_deg: float = Field(
        default=0.0, description="Rotation of the first vertex counter-clockwise from +X, in degrees."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddPolygonParams(BaseModel):
    """Parameters for adding a custom polygon to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the polygon to.")
    vertices: list[dict[str, float]] = Field(
        description="Ordered list of {x, y} vertex coordinates in millimetres (at least 3)."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class InspectSketchParams(BaseModel):
    """Parameters for inspecting an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to inspect.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddConstraintParams(BaseModel):
    """Parameters for adding a Sketcher constraint to an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to add the constraint to.")
    constraint_type: str = Field(
        description=(
            "Type of constraint to add. Supported: Horizontal, Vertical, Distance, "
            "Radius, Diameter, Angle."
        )
    )
    first_geometry_index: int = Field(
        description="Zero-based index of the first geometry the constraint references."
    )
    second_geometry_index: Optional[int] = Field(
        default=None,
        description=(
            "Zero-based index of a second geometry, required for two-geometry "
            "constraints (Distance between two geometries, Angle)."
        ),
    )
    value: Optional[float] = Field(
        default=None,
        description=(
            "Dimensional value for dimensional constraints (Distance, Radius, "
            "Diameter, Angle). Not used by Horizontal or Vertical."
        ),
    )
    name: Optional[str] = Field(
        default=None, description="Optional human-readable name for the constraint."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddConstraintResult(BaseModel):
    """Result of sketch_add_constraint."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the constraint was added to.")
    constraint_type: str = Field(description="Type of constraint that was added.")
    constraint_index: int = Field(description="Zero-based index of the new constraint in the sketch.")
    constraint: dict[str, Any] = Field(description="Inspected details of the created constraint.")
    constraint_count: int = Field(description="Total number of constraints in the sketch after creation.")
    fully_constrained: Optional[bool] = Field(
        default=None, description="Whether the sketch is fully constrained by the solver."
    )
    degrees_of_freedom: Optional[int] = Field(
        default=None, description="Solver degrees of freedom (DoF) remaining in the sketch."
    )
    recompute_ok: Optional[bool] = Field(
        default=None, description="Whether the document recompute succeeded after adding the constraint."
    )
    solver_status: Optional[str] = Field(
        default=None, description="Derived solver status: under_constrained, fully_constrained, redundant, conflicting, or None."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the constraint was added."
    )


class SketchDeleteConstraintParams(BaseModel):
    """Parameters for deleting a constraint from an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to delete the constraint from.")
    constraint_index: int = Field(description="Zero-based index of the constraint to delete.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchDeleteConstraintResult(BaseModel):
    """Result of sketch_delete_constraint."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the constraint was deleted from.")
    deleted_constraint_index: int = Field(description="Zero-based index of the deleted constraint.")
    deleted_constraint: dict[str, Any] = Field(
        description="Inspected details of the deleted constraint (captured before removal)."
    )
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before deletion."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after deletion."
    )
    fully_constrained: Optional[bool] = Field(
        default=None, description="Whether the sketch is fully constrained by the solver after deletion."
    )
    degrees_of_freedom: Optional[int] = Field(
        default=None, description="Solver degrees of freedom (DoF) remaining in the sketch after deletion."
    )
    recompute_ok: Optional[bool] = Field(
        default=None, description="Whether the document recompute succeeded after deleting the constraint."
    )
    solver_status: Optional[str] = Field(
        default=None, description="Derived solver status: under_constrained, fully_constrained, redundant, conflicting, or None."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the constraint was deleted."
    )


class SketchEditConstraintParams(BaseModel):
    """Parameters for editing an existing constraint in a sketch.

    Since FreeCAD 1.1.4 constraint ``Type`` and ``Value`` are read-only,
    editing is implemented as delete + recreate.  The replacement definition
    follows the same contract as ``sketch_add_constraint``.
    """

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch containing the constraint to edit.")
    constraint_index: int = Field(description="Zero-based index of the constraint to edit.")
    constraint_type: str = Field(
        description=(
            "New constraint type. Supported: Horizontal, Vertical, Distance, "
            "Radius, Diameter, Angle."
        )
    )
    first_geometry_index: int = Field(
        description="Zero-based index of the first geometry the replacement constraint references."
    )
    second_geometry_index: Optional[int] = Field(
        default=None,
        description=(
            "Zero-based index of a second geometry, required for two-geometry "
            "constraints (Distance between two geometries, Angle)."
        ),
    )
    value: Optional[float] = Field(
        default=None,
        description=(
            "Dimensional value for dimensional constraints (Distance, Radius, "
            "Diameter, Angle). Not used by Horizontal or Vertical."
        ),
    )
    name: Optional[str] = Field(
        default=None, description="Optional human-readable name for the replacement constraint."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditConstraintResult(BaseModel):
    """Result of sketch_edit_constraint."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch the constraint was edited in.")
    edited_constraint_index: int = Field(description="Zero-based index of the edited constraint.")
    constraint_before: dict[str, Any] = Field(
        description="Inspected details of the original constraint before editing."
    )
    constraint_after: dict[str, Any] = Field(
        description="Inspected details of the replacement constraint after editing."
    )
    constraint_count_before: Optional[int] = Field(
        default=None, description="Number of constraints before editing."
    )
    constraint_count_after: Optional[int] = Field(
        default=None, description="Number of constraints after editing."
    )
    fully_constrained: Optional[bool] = Field(
        default=None, description="Whether the sketch is fully constrained by the solver after editing."
    )
    degrees_of_freedom: Optional[int] = Field(
        default=None, description="Solver degrees of freedom (DoF) remaining in the sketch after editing."
    )
    recompute_ok: Optional[bool] = Field(
        default=None, description="Whether the document recompute succeeded after editing the constraint."
    )
    solver_status: Optional[str] = Field(
        default=None, description="Derived solver status: under_constrained, fully_constrained, redundant, conflicting, or None."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the constraint was edited."
    )


class SketchDeleteGeometryParams(BaseModel):
    """Parameters for deleting geometry from an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to delete geometry from.")
    geometry_index: int = Field(description="Zero-based index of the geometry to delete.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditLineParams(BaseModel):
    """Parameters for editing line geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the line in.")
    geometry_index: int = Field(description="Zero-based index of the line geometry to edit.")
    start_x: float = Field(default=0.0, description="New start X coordinate in millimetres.")
    start_y: float = Field(default=0.0, description="New start Y coordinate in millimetres.")
    end_x: float = Field(default=1.0, description="New end X coordinate in millimetres.")
    end_y: float = Field(default=0.0, description="New end Y coordinate in millimetres.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditCircleParams(BaseModel):
    """Parameters for editing circle geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the circle in.")
    geometry_index: int = Field(description="Zero-based index of the circle geometry to edit.")
    center_x: float = Field(default=0.0, description="New center X coordinate in millimetres.")
    center_y: float = Field(default=0.0, description="New center Y coordinate in millimetres.")
    radius: float = Field(default=5.0, description="New circle radius in millimetres (must be positive).")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditEllipseParams(BaseModel):
    """Parameters for editing ellipse geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the ellipse in.")
    geometry_index: int = Field(description="Zero-based index of the ellipse geometry to edit.")
    center_x: float = Field(default=0.0, description="New center X coordinate in millimetres.")
    center_y: float = Field(default=0.0, description="New center Y coordinate in millimetres.")
    major_radius: float = Field(
        default=5.0, description="New major (semi-axis) radius in millimetres (must be positive)."
    )
    minor_radius: float = Field(
        default=3.0, description="New minor (semi-axis) radius in millimetres (must be positive)."
    )
    rotation_deg: float = Field(
        default=0.0, description="Major-axis rotation counter-clockwise from +X, in degrees."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditRectangleParams(BaseModel):
    """Parameters for editing rectangle geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the rectangle in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the rectangle to edit."
    )
    x: float = Field(default=0.0, description="New lower-left X coordinate in millimetres (before rotation).")
    y: float = Field(default=0.0, description="New lower-left Y coordinate in millimetres (before rotation).")
    width: float = Field(default=5.0, description="New rectangle width in millimetres (must be positive).")
    height: float = Field(default=3.0, description="New rectangle height in millimetres (must be positive).")
    rotation_deg: float = Field(
        default=0.0, description="Rotation around the rectangle centre, in degrees."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditTriangleParams(BaseModel):
    """Parameters for editing triangle geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the triangle in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the triangle to edit."
    )
    vertices: list[dict[str, float]] = Field(
        description="Three ordered vertices as [{x, y}, {x, y}, {x, y}] in millimetres."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditRegularPolygonParams(BaseModel):
    """Parameters for editing regular polygon geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the regular polygon in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the regular polygon to edit."
    )
    center_x: float = Field(default=0.0, description="New centre X coordinate in millimetres.")
    center_y: float = Field(default=0.0, description="New centre Y coordinate in millimetres.")
    radius: float = Field(default=5.0, description="New circumradius in millimetres (must be positive).")
    sides: int = Field(default=5, description="Number of sides of the regular polygon.")
    rotation_deg: float = Field(
        default=0.0, description="Rotation of the first vertex counter-clockwise from +X, in degrees."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchEditPolygonParams(BaseModel):
    """Parameters for editing custom polygon geometry in an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the sketch to edit the polygon in.")
    geometry_index: int = Field(
        description="Zero-based index of the first line of the polygon to edit."
    )
    vertices: list[dict[str, float]] = Field(
        description="Ordered vertices as [{x, y}, ...] in millimetres."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchPadParams(BaseModel):
    """Parameters for creating a PartDesign::Pad from an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Pad profile.")
    length: float = Field(default=10.0, description="Extrusion length in millimetres (must be positive).")
    reversed: bool = Field(
        default=False, description="Whether to extrude in the reversed direction."
    )
    pad_name: str = Field(default="Pad", description="Name for the new PartDesign::Pad object.")
    body_name: str = Field(default="Body", description="Name for the PartDesign::Body (created if needed).")
    profile: Optional[str] = Field(
        default=None,
        description="Optional closed wire subelement name (e.g. 'Wire1') to use as the Pad profile. "
        "When omitted, the entire sketch is used as the profile.",
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


# ---------------------------------------------------------------------------
# Input schemas (per-operation) — minimal fields; validation is done manually
# in the tool handlers because Pydantic V2-style @validator is not guaranteed.
# ---------------------------------------------------------------------------


class SketchPocketParams(BaseModel):
    """Parameters for creating a PartDesign::Pocket from an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Pocket profile.")
    length: float = Field(default=10.0, description="Cut depth in millimetres (must be positive).")
    reversed: bool = Field(
        default=False, description="Whether to cut in the reversed direction."
    )
    pocket_name: str = Field(default="Pocket", description="Name for the new PartDesign::Pocket object.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the sketch.")
    profile: Optional[str] = Field(
        default=None,
        description="Optional closed wire subelement name (e.g. 'Wire1') to use as the Pocket profile. "
        "When omitted, the entire sketch is used as the profile.",
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAttachSupportParams(BaseModel):
    """Parameters for attaching a sketch to a support object's subelement."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to attach.")
    support_object_name: str = Field(
        description="Name of the object providing the support face (e.g. a Part::Box or PartDesign feature)."
    )
    support_subname: str = Field(
        description="Name of the support subelement, e.g. 'Face1'. Only planar faces are supported."
    )
    map_mode: str = Field(
        default="FlatFace",
        description="Attachment map mode. Only 'FlatFace' is verified for FreeCAD 1.1.4.",
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAttachSupportResult(BaseModel):
    """Result of sketch_attach_support."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the attached sketch.")
    support_object_name: str = Field(description="Name of the support object.")
    support_subname: str = Field(description="Name of the support subelement (e.g. 'Face1').")
    map_mode: str = Field(description="Attachment map mode that was set.")
    attachment_support: list[Any] = Field(
        description="Normalized AttachmentSupport readback: [{object, subelements}]."
    )
    map_mode_readback: Any = Field(
        default=None, description="MapMode value read back from the sketch after attachment."
    )
    placement: Any = Field(
        default=None, description="Sketch Placement read back after attachment and recompute."
    )
    fully_constrained: Optional[bool] = Field(
        default=None, description="Whether the sketch is fully constrained by the solver."
    )
    degrees_of_freedom: Optional[int] = Field(
        default=None, description="Solver degrees of freedom (DoF) remaining in the sketch."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the attachment."
    )


class SketchAddExternalGeometryParams(BaseModel):
    """Parameters for adding external geometry to a sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to edit.")
    source_object_name: str = Field(
        description="Name of the source object providing the external edge (e.g. a Part::Box or same-Body feature)."
    )
    source_subname: str = Field(
        description="Name of the source subelement, e.g. 'Edge1'. Only edges are supported."
    )
    defining: bool = Field(
        default=False, description="Whether the external geometry is defining for the sketch."
    )
    intersection: bool = Field(
        default=False, description="Whether the external geometry is an intersection."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SketchAddExternalGeometryResult(BaseModel):
    """Result of sketch_add_external_geometry."""

    document_id: str = Field(description="Validated document identifier.")
    sketch_name: str = Field(description="Name of the sketch edited.")
    source_object_name: str = Field(description="Name of the external source object.")
    source_subname: str = Field(description="Name of the source subelement (e.g. 'Edge1').")
    defining: bool = Field(description="Whether the external geometry is defining.")
    intersection: bool = Field(description="Whether the external geometry is an intersection.")
    external_geometry: list[Any] = Field(
        description="Normalized ExternalGeometry readback: [(object_name, [subelements])]."
    )
    external_geo: Any = Field(
        default=None, description="ExternalGeo value read back from the sketch after adding external geometry."
    )
    external_types: Any = Field(
        default=None, description="ExternalTypes value read back from the sketch after adding external geometry."
    )
    placement: Any = Field(
        default=None, description="Sketch Placement read back after adding external geometry and recompute."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the operation."
    )


class SketchRevolutionParams(BaseModel):
    """Parameters for creating a PartDesign::Revolution from an existing sketch."""

    document_id: str = Field(description="Existing document containing the sketch.")
    sketch_name: str = Field(description="Name of the Sketcher::SketchObject to use as the Revolution profile.")
    axis: str = Field(
        default="Z_Axis", description="Revolution axis: one of 'X_Axis', 'Y_Axis', 'Z_Axis' (principal origin axes)."
    )
    angle: float = Field(
        default=360.0, description="Revolution angle in degrees (must be positive, maximum 360)."
    )
    revolution_name: str = Field(default="Revolution", description="Name for the new PartDesign::Revolution object.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the sketch.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class PartDesignFilletParams(BaseModel):
    """Parameters for creating a PartDesign::Fillet on an existing solid feature."""

    document_id: str = Field(description="Existing document containing the target feature.")
    object_name: str = Field(description="Name of the solid feature to fillet.")
    edge_indices: list[int] = Field(
        description="1-based edge indices of the target feature to fillet (non-empty, unique)."
    )
    radius: float = Field(description="Fillet radius in millimetres (must be positive).")
    fillet_name: str = Field(default="Fillet", description="Name for the new PartDesign::Fillet object.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the target.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class PartDesignChamferParams(BaseModel):
    """Parameters for creating a PartDesign::Chamfer on an existing solid feature."""

    document_id: str = Field(description="Existing document containing the target feature.")
    object_name: str = Field(description="Name of the solid feature to chamfer.")
    edge_indices: list[int] = Field(
        description="1-based edge indices of the target feature to chamfer (non-empty, unique)."
    )
    size: float = Field(description="Chamfer size in millimetres (must be positive).")
    chamfer_name: str = Field(default="Chamfer", description="Name for the new PartDesign::Chamfer object.")
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the target.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class PartDesignLinearPatternParams(BaseModel):
    """Parameters for creating a PartDesign::LinearPattern on an existing solid feature."""

    document_id: str = Field(description="Existing document containing the target feature.")
    object_name: str = Field(description="Name of the solid feature to pattern.")
    direction: str = Field(
        description="Principal axis direction: 'X_Axis', 'Y_Axis', or 'Z_Axis'."
    )
    length: float = Field(description="Pattern length in millimetres (must be positive).")
    occurrences: int = Field(
        description="Number of pattern occurrences (must be >= 2)."
    )
    linear_pattern_name: str = Field(
        default="LinearPattern", description="Name for the new PartDesign::LinearPattern object."
    )
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the target.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class PartDesignPolarPatternParams(BaseModel):
    """Parameters for creating a PartDesign::PolarPattern on an existing solid feature."""

    document_id: str = Field(description="Existing document containing the target feature.")
    object_name: str = Field(description="Name of the solid feature to pattern.")
    axis: str = Field(
        description="Principal axis direction: 'X_Axis', 'Y_Axis', or 'Z_Axis'. "
        "Ignored for axis resolution when axis_reference is provided."
    )
    angle: float = Field(
        description="Pattern angle in degrees (must be finite, positive, and at most 360)."
    )
    occurrences: int = Field(
        description="Number of pattern occurrences (must be >= 2)."
    )
    polar_pattern_name: str = Field(
        default="PolarPattern", description="Name for the new PartDesign::PolarPattern object."
    )
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the target.")
    axis_reference: Optional[str] = Field(
        default=None,
        description="Optional explicit axis reference as '<object_name>.<subelement>' "
        "(e.g. 'Pad.Edge1' or 'Body.Origin.Z_Axis'). When provided, takes precedence over "
        "the 'axis' parameter for axis resolution. The referenced object must exist in the "
        "document and the subelement must be a valid edge or datum reference. Invalid or "
        "unresolvable references fail with a structured error; no silent fallback to the "
        "target feature's edge is performed."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class PartDesignMirroredParams(BaseModel):
    """Parameters for creating a PartDesign::Mirrored on an existing solid feature."""

    document_id: str = Field(description="Existing document containing the target feature.")
    object_name: str = Field(description="Name of the solid feature to mirror.")
    plane: str = Field(
        description="Mirror plane: 'XY_Plane', 'XZ_Plane', or 'YZ_Plane'."
    )
    mirrored_name: str = Field(
        default="Mirrored", description="Name for the new PartDesign::Mirrored object."
    )
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the target.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class PartDesignThicknessParams(BaseModel):
    """Parameters for creating a PartDesign::Thickness on an existing solid feature."""

    document_id: str = Field(description="Existing document containing the target feature.")
    object_name: str = Field(description="Name of the solid feature to apply thickness to.")
    thickness: float = Field(
        description="Wall thickness in millimetres (must be finite and positive)."
    )
    reversed: bool = Field(
        default=False, description="Whether to offset in the reversed direction."
    )
    thickness_name: str = Field(
        default="Thickness", description="Name for the new PartDesign::Thickness object."
    )
    body_name: str = Field(default="Body", description="Name of the PartDesign::Body containing the target.")
    faces: list[int] = Field(
        default=[],
        description="1-based face indices of the target feature to remove/open (e.g. [6])."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class RecomputeParams(BaseModel):
    """Parameters for recomputing a document."""

    document_id: str = Field(description="Document to recompute.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ListObjectsParams(BaseModel):
    """Parameters for listing objects in a document."""

    document_id: str = Field(description="Document to list objects from.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class InspectObjectParams(BaseModel):
    """Parameters for inspecting a single object."""

    document_id: str = Field(description="Document containing the object.")
    object_name: str = Field(description="Name of the object to inspect.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class GetDocumentHierarchyParams(BaseModel):
    """Parameters for getting the document ownership hierarchy."""

    document_id: str = Field(description="Document to get hierarchy from.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ValidateDocParams(BaseModel):
    """Parameters for validating a document's geometry."""

    document_id: str = Field(description="Document to validate.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ValidateReopenParams(BaseModel):
    """Parameters for validating that a document survives save, close and reopen."""

    document_id: str = Field(description="Document to persist, close and reopen.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SaveDocumentParams(BaseModel):
    """Parameters for explicitly saving a document."""

    document_id: str = Field(description="Document to save.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class CopyShapeParams(BaseModel):
    """Parameters for copying an exact shape from one document to another."""

    source_document_id: str = Field(description="Document whose object's shape to copy.")
    source_object_name: str = Field(description="Name of the source object carrying the shape to copy.")
    target_document_id: str = Field(description="Document receiving the copied shape.")
    target_object_name: str = Field(description="Name for the new object holding the copied shape in the target.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class CopyShapeResult(BaseModel):
    """Result of copying a shape between documents."""

    source_document_id: str = Field(description="Source document identifier.")
    source_object_name: str = Field(description="Source object name.")
    target_document_id: str = Field(description="Target document identifier.")
    target_object_name: str = Field(description="Target object name.")
    same_document: bool = Field(description="Whether source and target are the same document.")
    source_shape_type: Optional[str] = Field(description="ShapeType of the source object.")
    source_is_valid: Optional[bool] = Field(description="Whether the source shape is valid.")
    source_volume_mm3: Optional[float] = Field(description="Source shape volume in cubic millimetres.")
    source_solid_count: Optional[int] = Field(description="Number of solids in the source shape.")
    source_bounding_box: Optional[dict[str, float]] = Field(description="Source bounding box with xmin/ymin/zmin/xmax/ymax/zmax.")
    target_shape_type: Optional[str] = Field(description="ShapeType of the copied target object.")
    target_is_valid: Optional[bool] = Field(description="Whether the copied target shape is valid.")
    target_volume_mm3: Optional[float] = Field(description="Copied target shape volume in cubic millimetres.")
    target_solid_count: Optional[int] = Field(description="Number of solids in the copied target shape.")
    target_bounding_box: Optional[dict[str, float]] = Field(description="Copied target bounding box.")
    saved_path: str = Field(description="Filesystem path to the saved target document.")
    revision: Optional[int] = Field(description="Target document revision after the copy.")


class CreateSnapshotParams(BaseModel):
    """Parameters for creating a revision snapshot of a saved document."""

    document_id: str = Field(description="Document to snapshot.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class CreateSnapshotResult(BaseModel):
    """Result of creating a revision snapshot."""

    document_id: str = Field(description="Document that was snapshotted.")
    revision: int = Field(description="Revision number associated with the snapshot.")
    snapshot_path: str = Field(description="Filesystem path to the snapshot .fcstd file.")
    meta_path: str = Field(description="Filesystem path to the snapshot metadata sidecar.")


class ListSnapshotsParams(BaseModel):
    """Parameters for listing revision snapshots of a document."""

    document_id: str = Field(description="Document whose snapshots to list.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ListSnapshotsResult(BaseModel):
    """Result of listing revision snapshots."""

    document_id: str = Field(description="Document whose snapshots were listed.")
    snapshots: list[dict[str, Any]] = Field(
        description="List of snapshot metadata dicts, sorted by revision ascending."
    )
    count: int = Field(description="Number of snapshots listed.")


class RestoreSnapshotParams(BaseModel):
    """Parameters for restoring a document from a revision snapshot."""

    document_id: str = Field(description="Document to restore.")
    revision: int = Field(
        description="Revision number of the snapshot to restore."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class RestoreSnapshotResult(BaseModel):
    """Result of restoring a document from a revision snapshot."""

    document_id: str = Field(description="Document that was restored.")
    previous_revision: int = Field(description="Revision number before restoration.")
    restored_revision: int = Field(description="Revision number after restoration.")
    snapshot_revision: int = Field(description="Revision number of the snapshot used.")
    restored_from_snapshot: bool = Field(description="Whether the restore came from a snapshot.")
    preservation_snapshot: Optional[dict[str, Any]] = Field(
        default=None, description="Preservation snapshot info (current state before restore)."
    )
    validation: Optional[dict[str, Any]] = Field(
        default=None, description="Reopen validation results after restoration."
    )


class DeleteObjectParams(BaseModel):
    """Parameters for deleting an object from a document."""

    document_id: str = Field(description="Document containing the object to delete.")
    object_name: str = Field(description="Name of the object to delete.")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class ExportStepParams(BaseModel):
    """Parameters for exporting objects to STEP format."""

    document_id: str = Field(description="Document to export from.")
    object_names: Optional[list[str]] = Field(
        default=None,
        description="Optional list of object names to export. If omitted, all Part objects are exported.",
    )
    step_path: Optional[str] = Field(
        default=None,
        description="Optional absolute path for the STEP file. If omitted, defaults to <workspace>/<doc_id>.step.",
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class BooleanCutParams(BaseModel):
    """Parameters for subtracting one Part shape from another."""

    document_id: str = Field(description="Existing document containing both objects.")
    base_object: str = Field(
        description="Name of the object to retain after subtraction."
    )
    tool_object: str = Field(
        description="Name of the object to subtract from the base object."
    )
    result_name: Optional[str] = Field(
        default=None,
        description=(
            "Optional name for the resulting object (default 'Cut1'). An "
            "existing name is suffixed rather than overwritten."
        ),
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class BooleanFuseParams(BaseModel):
    """Parameters for fusing two Part shapes."""

    document_id: str = Field(description="Existing document containing both objects.")
    base_object: str = Field(
        description="Name of the first object to fuse."
    )
    tool_object: str = Field(
        description="Name of the second object to fuse into the base object."
    )
    result_name: Optional[str] = Field(
        default=None,
        description=(
            "Optional name for the resulting object (default 'Fuse1'). An "
            "existing name is suffixed rather than overwritten."
        ),
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class BooleanCommonParams(BaseModel):
    """Parameters for intersecting two Part shapes."""

    document_id: str = Field(description="Existing document containing both objects.")
    base_object: str = Field(
        description="Name of the first object to intersect."
    )
    tool_object: str = Field(
        description="Name of the second object to intersect with the base object."
    )
    result_name: Optional[str] = Field(
        default=None,
        description=(
            "Optional name for the resulting object (default 'Common1'). An "
            "existing name is suffixed rather than overwritten."
        ),
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


# ---------------------------------------------------------------------------
# Tank and tubular coil input schemas
# ---------------------------------------------------------------------------

class TankParams(BaseModel):
    """Parameters for creating a tank (rectangular box)."""

    document_id: str = Field(description="Existing document to add the tank to.")
    object_name: str = Field(default="Tank1", description="Name for the new Tank object.")
    length: float = Field(default=20.0, description="Length in millimetres (must be positive).")
    width: float = Field(default=15.0, description="Width in millimetres (must be positive).")
    height: float = Field(default=10.0, description="Height in millimetres (must be positive).")
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class TubularCoilParams(BaseModel):
    """Parameters for creating a tubular coil (helix with pipe)."""

    document_id: str = Field(description="Existing document to add the coil to.")
    object_name: str = Field(default="Coil1", description="Name for the new Coil object.")
    coil_radius: float = Field(
        default=10.0, description="Radius of the coil center path in millimetres (must be positive)."
    )
    tube_radius: float = Field(
        default=2.0, description="Radius of the tube in millímetros (must be positive)."
    )
    num_turns: int = Field(default=5, description="Number of coil turns (must be positive).")
    pitch: float = Field(
        default=5.0, description="Pitch (height per turn) in millimetres (must be positive)."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SweepWireParams(BaseModel):
    """Parameters for sweeping a circular profile along a Wire or analytical Helix."""

    document_id: str = Field(description="Existing document containing the spine Wire or helix parameters.")
    spine_type: Literal["wire", "helix"] = Field(
        default="wire",
        description="Sweep spine type. 'wire' uses an existing standalone object; 'helix' builds an in-memory analytical helix.",
    )
    spine_object_name: Optional[str] = Field(
        default=None,
        description="Name of the existing standalone object whose Shape is a Wire (e.g. 'ProcessCoilCenterline'). Required for spine_type='wire'; ignored for 'helix'.",
    )
    helix_radius: Optional[float] = Field(
        default=None,
        description="Helix centerline radius in millimetres. Required and must be positive and finite for spine_type='helix'.",
    )
    helix_pitch: Optional[float] = Field(
        default=None,
        description="Helix pitch in millimetres (vertical advance per turn). Required and must be positive and finite for spine_type='helix'.",
    )
    helix_height: Optional[float] = Field(
        default=None,
        description="Helix height in millimetres. Required and must be positive and finite for spine_type='helix'.",
    )
    helix_handedness: Literal["right", "left"] = Field(
        default="right",
        description="Helix handedness for spine_type='helix'.",
    )
    helix_start_z: float = Field(
        default=0.0,
        description="Vertical offset in millimetres applied to the helix start. Must be finite for spine_type='helix'.",
    )
    @field_validator(
        "diameter",
        "inner_diameter",
        "helix_radius",
        "helix_pitch",
        "helix_height",
        "helix_start_z",
        mode="before",
    )
    @classmethod
    def _reject_boolean_numeric(cls, value: Any) -> Any:
        # JSON cannot distinguish boolean from int at the transport layer, but
        # Pydantic coerces bool to float by default. Reject booleans explicitly
        # so malformed numeric inputs do not silently become geometry.
        if isinstance(value, bool):
            raise ValueError("must be a finite number, not a boolean")
        return value

    diameter: float = Field(
        description="Outer profile diameter in millimetres (must be positive). For the IWBH ProcessCoilTube this is 76.2."
    )
    inner_diameter: Optional[float] = Field(
        default=None,
        description="Optional inner diameter in millimetres for a hollow pipe sweep. "
        "When provided, must be positive and strictly smaller than diameter.",
    )
    object_name: str = Field(
        default="ProcessCoilTube", description="Name for the new standalone Part::Feature solid."
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace."
    )


class SweepWireResult(BaseModel):
    """Result of freecad_sweep_wire: one standalone solid swept along a Wire spine."""

    document_id: str = Field(description="Validated document identifier.")
    object_name: str = Field(description="Name of the new standalone Part::Feature solid.")
    type: str = Field(description="FreeCAD TypeId, 'Part::Feature'.")
    shape_type: str = Field(description="Shape.ShapeType of the resulting shape ('Solid').")
    spine_object_name: Optional[str] = Field(
        default=None,
        description="Name of the Wire used as the sweep spine in wire mode; null for analytical helix mode.",
    )
    diameter: float = Field(description="Outer profile diameter in millimetres.")
    radius: float = Field(description="Outer profile radius in millimetres (diameter / 2).")
    inner_diameter: Optional[float] = Field(
        default=None, description="Inner profile diameter in millimetres (hollow pipe only)."
    )
    wall_thickness: Optional[float] = Field(
        default=None, description="Pipe wall thickness in millimetres ((diameter - inner_diameter) / 2)."
    )
    is_hollow: bool = Field(default=False, description="Whether the result is a hollow pipe.")
    volume: float = Field(description="Volume of the resulting solid in mm^3.")
    solids_count: int = Field(description="Number of solids in the resulting shape (always 1).")
    bounding_box: Optional[dict[str, float]] = Field(
        default=None, description="Bounding box of the resulting solid, when available."
    )
    meta_before: Optional[dict[str, Any]] = Field(
        default=None, description="Document metadata side-car before the operation."
    )


# ---------------------------------------------------------------------------
# Bridge helper
# ---------------------------------------------------------------------------


def _make_bridge(settings: Settings) -> FreeCadBridge:
    """Create a FreeCadBridge from the given settings."""
    return FreeCadBridge.from_settings(settings)


def _run_bridge_op(
    bridge: FreeCadBridge,
    op: str,
    params: dict[str, Any],
    *,
    timeout: Optional[float] = None,
) -> dict[str, Any] | CallToolResult:
    """Run a bridge operation and return the result dict, or a CallToolResult on failure."""
    request_id = str(uuid.uuid4())
    try:
        result = DirectBackend(bridge).execute(
            BuildRequest(op, params, timeout, request_id=request_id)
        )
    except FreeCadOperationError as exc:
        diagnostic = {
            "op": op,
            "error_type": exc.error_type,
            "stage": exc.stage,
            "message": str(exc),
            "details": exc.details,
            "request_id": exc.request_id,
            "params": {
                key: params[key]
                for key in ("document_id", "object_name")
                if key in params
            },
        }
        return CallToolResult(
            is_error=True,
            content=[TextContent(type="text", text=json.dumps(diagnostic, default=str))],
        )
    data = result.data or {}
    return cast(dict[str, Any], dict(data.items()))


# ---------------------------------------------------------------------------
# Modelling tools
# ---------------------------------------------------------------------------


def _register_tools(server: Any, settings: Settings) -> None:
    """Internal: register all modelling tools on the MCP server.

    This is called from ``tools/__init__.py``'s ``register_all``.
    """

    # ------------------------------------------------------------------
    # create_document
    # ------------------------------------------------------------------
    @server.tool(
        name="create_document",
        title="Create document",
        description=(
            "Create a new empty FreeCAD document and save it atomically to the "
            "controlled workspace. The *document_id* is validated to be a safe "
            "filename (letters, digits, '.', '_', '-', max 64 chars).  The "
            "document is stored under ``<workspace>/<document_id>.fcstd`` and "
            "its metadata revision is set to 1.  Use ``create_box`` or "
            "``create_cylinder`` to add geometry."
        ),
        structured_output=True,
    )
    def create_document_tool(params: CreateDocumentParams) -> DocumentList:
        """Create a new document and return basic info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "create_document", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        # Build object list (empty for a fresh document)
        objects = []
        return DocumentList(
            document_id=params.document_id,
            objects=objects,
        )

    # ------------------------------------------------------------------
    # create_box
    # ------------------------------------------------------------------
    @server.tool(
        name="create_box",
        title="Create box",
        description=(
            "Add a Part::Box to an existing document.  The document is locked "
            "exclusively during the operation; other processes cannot modify it "
            "concurrently.  Parameters *length*, *width*, *height* must be "
            "positive numbers (millimetres)."
        ),
        structured_output=True,
    )
    def create_box_tool(params: CreateBoxParams) -> ObjectInfo:
        """Create a box and return its info."""
        # Manual positive-check (Pydantic doesn't enforce it strictly here)
        validate_direct_request("create_box", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "length": params.length,
            "width": params.width,
            "height": params.height,
            "x": params.x,
            "y": params.y,
            "z": params.z,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "create_box", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        info = ObjectInfo(
            name=params.object_name,
            type=result.get("type", "Part::Box"),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
        )
        return info

    # ------------------------------------------------------------------
    # create_cylinder
    # ------------------------------------------------------------------
    @server.tool(
        name="create_cylinder",
        title="Create cylinder",
        description=(
            "Add a Part::Cylinder to an existing document.  The document is "
            "locked exclusively during the operation.  Parameters *radius* and "
            "*height* must be positive numbers (millimetres)."
        ),
        structured_output=True,
    )
    def create_cylinder_tool(params: CreateCylinderParams) -> ObjectInfo:
        """Create a cylinder and return its info."""
        validate_direct_request("create_cylinder", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "radius": params.radius,
            "height": params.height,
            "x": params.x,
            "y": params.y,
            "z": params.z,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "create_cylinder", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        info = ObjectInfo(
            name=params.object_name,
            type=result.get("type", "Part::Cylinder"),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            radius=result.get("radius"),
            height=result.get("height"),
        )
        return info

    # ------------------------------------------------------------------
    # set_parameter
    # ------------------------------------------------------------------
    @server.tool(
        name="set_parameter",
        title="Set parameter",
        description=(
            "Change a whitelisted parameter on an existing object.  Currently "
            "whitelisted properties are:\n"
            "  - Box: Length, Width, Height\n"
            "  - Cylinder: Radius, Height\n"
            "The value must be a positive number (millimetres).  The document "
            "is locked exclusively during the operation."
        ),
        structured_output=True,
    )
    def set_parameter_tool(params: SetParameterParams) -> ObjectInfo:
        """Set a parameter and return the object's updated info."""
        validate_direct_request("set_parameter", {"property": params.property_name, "value": params.value})

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "property": params.property_name,
            "value": params.value,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "set_parameter", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        info = ObjectInfo(
            name=params.object_name,
            type=result.get("type", ""),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
            radius=result.get("radius"),
        )
        return info

    # ------------------------------------------------------------------
    # set_placement
    # ------------------------------------------------------------------
    @server.tool(
        name="set_placement",
        title="Set placement",
        description=(
            "Change the position (X/Y/Z) of an existing Box or Cylinder without "
            "recreating it.  The object's existing Rotation is preserved and only "
            "its translation is updated.  Supported object types are Part::Box "
            "and Part::Cylinder.  The document is locked exclusively during the "
            "operation and saved atomically."
        ),
        structured_output=True,
    )
    def set_placement_tool(params: SetPlacementParams) -> ObjectInfo:
        """Set the placement of an existing object and return its updated info."""
        # Manual finite-number check before delegating to the bridge.
        for name, value in (("x", params.x), ("y", params.y), ("z", params.z)):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        # Mutual-exclusivity pre-check for rotation forms.
        has_axis_angle = params.rotation_axis is not None or params.rotation_angle_deg is not None
        has_quaternion = params.rotation_quaternion is not None
        if has_axis_angle and has_quaternion:
            raise ValueError(
                "rotation_axis/rotation_angle_deg and rotation_quaternion are "
                "mutually exclusive; provide only one rotation form."
            )

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "x": params.x,
            "y": params.y,
            "z": params.z,
            "workspace": params.workspace or "",
        }
        if params.rotation_axis is not None:
            bridge_params["rotation_axis"] = params.rotation_axis
        if params.rotation_angle_deg is not None:
            bridge_params["rotation_angle_deg"] = params.rotation_angle_deg
        if params.rotation_quaternion is not None:
            bridge_params["rotation_quaternion"] = params.rotation_quaternion
        result = _run_bridge_op(bridge, "set_placement", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        info = ObjectInfo(
            name=params.object_name,
            type=result.get("type", ""),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
            radius=result.get("radius"),
            placement_x=result.get("placement_x"),
            placement_y=result.get("placement_y"),
            placement_z=result.get("placement_z"),
            rotation_quaternion=result.get("rotation_quaternion"),
            rotation_axis=result.get("rotation_axis"),
            rotation_angle_deg=result.get("rotation_angle_deg"),
        )
        return info

    # ------------------------------------------------------------------
    # create_wire
    # ------------------------------------------------------------------
    @server.tool(
        name="create_wire",
        title="Create wire",
        description=(
            "Create a standalone Part::Feature holding a Wire from a list of "
            "points or from ordered line/arc segments.  The wire is kept "
            "outside any PartDesign Body.Group so it can be used as a spine "
            "for sketch_additive_pipe / sketch_subtractive_pipe.  Points must "
            "number at least 2 with finite coordinates and no zero-length "
            "consecutive segments.  When closed is true, the last point "
            "connects back to the first.  Alternatively, ``segments`` provides "
            "an ordered list of line and arc segments (arc defined by start, "
            "middle, end points) assembled into one connected wire.  The "
            "document is locked, recomputed, saved atomically, and its "
            "revision is bumped."
        ),
        structured_output=True,
    )
    def create_wire_tool(params: CreateWireParams) -> ObjectInfo:
        """Create a wire from points or segments and return its info."""
        # Manual validation before delegating to the bridge.
        if not params.wire_name.strip():
            raise ValueError("wire_name must not be empty.")
        if not isinstance(params.closed, bool):
            raise ValueError("closed must be a boolean.")

        segments = params.segments
        helix = params.helix
        if helix is not None:
            # Analytical helix mode: mutually exclusive with points/segments/closed.
            if segments is not None:
                raise ValueError("helix is mutually exclusive with segments.")
            if params.points:
                raise ValueError("helix is mutually exclusive with points.")
            if params.closed:
                raise ValueError("helix is mutually exclusive with closed.")
            seen_segments = None
        elif segments is not None:
            if not isinstance(segments, list) or len(segments) < 1:
                raise ValueError("segments must be a non-empty list of wire segments.")
            seen_segments: list[dict[str, Any]] = []
            for idx, segment in enumerate(segments):
                seg = segment.model_dump()
                seg_type = seg.get("type")
                if seg_type not in ("line", "arc"):
                    raise ValueError(
                        f"segments[{idx}].type must be 'line' or 'arc', got {seg_type!r}."
                    )
                _parse_wire_point(seg.get("start"), f"segments[{idx}].start")
                _parse_wire_point(seg.get("end"), f"segments[{idx}].end")
                if seg_type == "arc":
                    if seg.get("middle") is None:
                        raise ValueError(
                            f"segments[{idx}].middle is required for arc segments."
                        )
                    _parse_wire_point(
                        seg.get("middle"), f"segments[{idx}].middle"
                    )
                seen_segments.append(seg)
        else:
            # Backward-compatible points-based API.
            if not isinstance(params.points, list) or len(params.points) < 2:
                raise ValueError(
                    "points must be a list of at least 2 {x, y, z} objects."
                )
            seen_segments = []
            seen_points: list[tuple[float, float, float]] = []
            for idx, pt in enumerate(params.points):
                px, py, pz = _parse_wire_point(pt, f"points[{idx}]")
                seen_points.append((px, py, pz))
            pair_count = len(seen_points) if params.closed else len(seen_points) - 1
            for i in range(pair_count):
                a = seen_points[i]
                b = seen_points[(i + 1) % len(seen_points)]
                if a == b:
                    raise ValueError(
                        f"points[{i}] and points[{(i + 1) % len(seen_points)}] are "
                        f"identical (zero-length segment)."
                    )
            for i in range(len(seen_points) - 1):
                a = seen_points[i]
                b = seen_points[i + 1]
                seen_segments.append(
                    {
                        "type": "line",
                        "start": {"x": a[0], "y": a[1], "z": a[2]},
                        "end": {"x": b[0], "y": b[1], "z": b[2]},
                        "middle": None,
                    }
                )

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "wire_name": params.wire_name,
            "segments": seen_segments if segments is not None else None,
            "points": None if helix is not None else params.points,
            "closed": False if helix is not None else params.closed,
            "helix": helix,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "create_wire", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        raw_info = result.get("info", result) if isinstance(result, dict) else {}
        info = ObjectInfo(
            name=result.get("object_name", params.wire_name),
            type=result.get("type", ""),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            placement_x=result.get("placement_x"),
            placement_y=result.get("placement_y"),
            placement_z=result.get("placement_z"),
            bounding_box=result.get("bounding_box"),
        )
        return info

    # ------------------------------------------------------------------
    # get_body_tip
    # ------------------------------------------------------------------
    @server.tool(
        name="get_body_tip",
        title="Get body tip",
        description=(
            "Return the current Tip of a PartDesign::Body: its internal Name, "
            "TypeId, and bounded shape information (validity, volume, solid "
            "count).  This is a read-only inspection; it does not modify the "
            "document.  Use stable internal object names, not mutable Labels."
        ),
        structured_output=True,
    )
    def get_body_tip_tool(params: GetBodyTipParams) -> dict[str, Any]:
        """Read the Tip of a PartDesign::Body and return bounded tip info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "get_body_tip", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return result

    # ------------------------------------------------------------------
    # set_body_tip
    # ------------------------------------------------------------------
    @server.tool(
        name="set_body_tip",
        title="Set body tip",
        description=(
            "Set the Tip of a PartDesign::Body to an existing feature that is "
            "already a member of that Body's Group.  The Tip must produce a "
            "valid Part solid after recompute; otherwise the previous Tip is "
            "restored and the operation is rejected.  The document is locked, "
            "recomputed, saved atomically, and its revision is bumped on "
            "success.  Use stable internal object names, not mutable Labels."
        ),
        structured_output=True,
    )
    def set_body_tip_tool(params: SetBodyTipParams) -> dict[str, Any]:
        """Set the Tip of a PartDesign::Body and return the updated tip info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "tip_name": params.tip_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "set_body_tip", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return result

    # ------------------------------------------------------------------
    # reorder_body_features
    # ------------------------------------------------------------------
    @server.tool(
        name="reorder_body_features",
        title="Reorder body features",
        description=(
            "Reorder the features within a PartDesign::Body's Group using a "
            "new ordered list of internal object names.  The reorder is only "
            "accepted if every object remains a Group member, the membership "
            "set is unchanged, and dependency order (OutList/InList) is "
            "preserved.  After reordering, the current Body.Tip must still "
            "produce a valid Part solid; otherwise the previous Group order is "
            "restored and the operation is rejected.  The document is locked, "
            "recomputed, saved atomically, and its revision is bumped on "
            "success.  Use stable internal object names, not mutable Labels."
        ),
        structured_output=True,
    )
    def reorder_body_features_tool(params: ReorderBodyFeaturesParams) -> dict[str, Any]:
        """Reorder the features of a PartDesign::Body and return the new order."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "new_order": params.new_order,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "reorder_body_features", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return result

    # ------------------------------------------------------------------
    # recompute
    # ------------------------------------------------------------------
    @server.tool(
        name="recompute",
        title="Recompute document",
        description=(
            "Recompute the active document geometry.  Useful after modifying "
            "parameters to update the model.  The document is locked during "
            "the operation."
        ),
        structured_output=True,
    )
    def recompute_tool(params: RecomputeParams) -> dict[str, Any]:
        """Recompute the document and return a status dict."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "recompute", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return result

    # ------------------------------------------------------------------
    # list_objects
    # ------------------------------------------------------------------
    @server.tool(
        name="list_objects",
        title="List objects",
        description=(
            "List all objects in a document, returning their names, types, "
            "and basic geometry information (shape type, volume, dimensions)."
        ),
        structured_output=True,
    )
    def list_objects_tool(params: ListObjectsParams) -> DocumentList:
        """List objects and return structured info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "list_objects", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        objects = []
        for obj in result.get("objects", []):
            oi = ObjectInfo(
                name=obj.get("name", ""),
                type=obj.get("type", ""),
                label=obj.get("label"),
                shape_type=obj.get("shape_type"),
                volume=obj.get("volume"),
                length=obj.get("length"),
                width=obj.get("width"),
                height=obj.get("height"),
                radius=obj.get("radius"),
            )
            objects.append(oi)

        all_valid = result.get("all_valid")
        meta = result.get("meta", {}) or {}
        return DocumentList(
            document_id=params.document_id,
            objects=objects,
            all_valid=all_valid,
            revision=meta.get("revision"),
            created_at=meta.get("created_at"),
            last_saved_at=meta.get("last_saved_at"),
            last_modified_at=meta.get("last_modified_at"),
        )

    # ------------------------------------------------------------------
    # inspect_object
    # ------------------------------------------------------------------
    @server.tool(
        name="inspect_object",
        title="Inspect object",
        description=(
            "Return detailed information about a single object by name, "
            "including its type, shape type, volume, and dimensional "
            "parameters (Length/Width/Height/Radius)."
        ),
        structured_output=True,
    )
    def inspect_object_tool(params: InspectObjectParams) -> ObjectInfo:
        """Inspect a single object and return its info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "inspect_object", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        raw_info = result.get("info", {}) or {}
        return ObjectInfo(
            name=raw_info.get("name", params.object_name),
            type=raw_info.get("type", ""),
            label=raw_info.get("label"),
            shape_type=raw_info.get("shape_type"),
            volume=raw_info.get("volume"),
            length=raw_info.get("length"),
            width=raw_info.get("width"),
            height=raw_info.get("height"),
            radius=raw_info.get("radius"),
            depends_on=raw_info.get("depends_on", []),
            depended_on_by=raw_info.get("depended_on_by", []),
            placement_x=raw_info.get("placement_x"),
            placement_y=raw_info.get("placement_y"),
            placement_z=raw_info.get("placement_z"),
            rotation_quaternion=raw_info.get("rotation_quaternion"),
            rotation_axis=raw_info.get("rotation_axis"),
            rotation_angle_deg=raw_info.get("rotation_angle_deg"),
            bounding_box=raw_info.get("bounding_box"),
        )

    # ------------------------------------------------------------------
    # copy_shape
    # ------------------------------------------------------------------
    @server.tool(
        name="copy_shape",
        title="Copy shape between documents",
        description=(
            "Copy an exact geometric Shape from one document into another as an "
            "independent ``Part::Feature``.  The source object and its document "
            "are never modified; the target object is not linked to the source. "
            "Returns source and target object information including bounding "
            "boxes, volume, solid count, and validity."
        ),
        structured_output=True,
    )
    def copy_shape_tool(params: CopyShapeParams) -> CopyShapeResult:
        """Copy a shape between documents and return object info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "source_document_id": params.source_document_id,
            "source_object_name": params.source_object_name,
            "target_document_id": params.target_document_id,
            "target_object_name": params.target_object_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "copy_shape", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        raw = result.get("result", {}) or {}
        return CopyShapeResult(
            source_document_id=raw.get("source_document_id", params.source_document_id),
            source_object_name=raw.get("source_object_name", params.source_object_name),
            target_document_id=raw.get("target_document_id", params.target_document_id),
            target_object_name=raw.get("target_object_name", params.target_object_name),
            same_document=raw.get("same_document", False),
            source_shape_type=raw.get("source_shape_type"),
            source_is_valid=raw.get("source_is_valid"),
            source_volume_mm3=raw.get("source_volume_mm3"),
            source_solid_count=raw.get("source_solid_count"),
            source_bounding_box=raw.get("source_bounding_box"),
            target_shape_type=raw.get("target_shape_type"),
            target_is_valid=raw.get("target_is_valid"),
            target_volume_mm3=raw.get("target_volume_mm3"),
            target_solid_count=raw.get("target_solid_count"),
            target_bounding_box=raw.get("target_bounding_box"),
            saved_path=raw.get("saved_path", ""),
            revision=raw.get("revision"),
        )

    # ------------------------------------------------------------------
    # shape_to_shape
    # ------------------------------------------------------------------
    @server.tool(
        name="shape_to_shape",
        title="Compare two shapes",
        description=(
            "Read-only geometry validation between two existing objects in a "
            "document.  Reports whether each object has a valid, non-null Shape, "
            "whether the two Shapes intersect (positive volume), touch (contact "
            "with zero volume), and the minimum distance between them.  Units are "
            "millimetres (mm) for distance and cubic millimetres (mm^3) for "
            "volume.  No object is created, modified, recomputed, or saved and the "
            "document revision is not changed."
        ),
        structured_output=True,
    )
    def shape_to_shape_tool(params: ShapeToShapeParams) -> ShapeToShapeResult:
        """Compare two shapes read-only and return the comparison result."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "second_object_name": params.second_object_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "shape_to_shape", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return ShapeToShapeResult(
            document_id=params.document_id,
            object_name=params.object_name,
            second_object_name=params.second_object_name,
            object1_has_shape=result.get("object1_has_shape", False),
            object1_is_null=result.get("object1_is_null"),
            object1_is_valid=result.get("object1_is_valid"),
            object2_has_shape=result.get("object2_has_shape", False),
            object2_is_null=result.get("object2_is_null"),
            object2_is_valid=result.get("object2_is_valid"),
            intersects=result.get("intersects"),
            intersection_volume_mm3=result.get("intersection_volume_mm3"),
            touching=result.get("touching"),
            min_distance_mm=result.get("min_distance_mm"),
            reliable=result.get("reliable", False),
            unavailable_reason=result.get("unavailable_reason"),
        )

    # ------------------------------------------------------------------
    # get_document_hierarchy
    # ------------------------------------------------------------------
    @server.tool(
        name="get_document_hierarchy",
        title="Get document hierarchy",
        description=(
            "Return the ownership hierarchy of all objects in a document. "
            "This exposes the document's containment structure (Body.Group, "
            "Assembly.Group, JointGroup.Group) separately from dependency "
            "relationships (InList/OutList). The result is a tree rooted at "
            "the document, with nodes for each object containing its name, "
            "type, and children (if it is a container)."
        ),
        structured_output=True,
    )
    def get_document_hierarchy_tool(params: GetDocumentHierarchyParams) -> DocumentHierarchy:
        """Get the document ownership hierarchy."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "get_document_hierarchy", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return DocumentHierarchy(
            document_id=result["result"]["document_id"],
            hierarchy=result["result"]["hierarchy"],
        )

    # ------------------------------------------------------------------
    # freecad_inspect_document
    # ------------------------------------------------------------------
    @server.tool(
        name="freecad_inspect_document",
        title="Inspect document",
        description=(
            "Return a complete read-only inventory of every object in a "
            "FreeCAD document, including group / Body membership, hierarchy "
            "(parents / children), dependency references, and optional "
            "geometry and placement information.  One failing object "
            "inspection does not abort the rest of the inventory."
        ),
        structured_output=True,
    )
    def freecad_inspect_document_tool(params: InspectDocumentParams) -> InspectDocumentResult:
        """Inspect an entire document and return its full object inventory."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "include_geometry": params.include_geometry,
            "include_placement": params.include_placement,
            "include_dependencies": params.include_dependencies,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "freecad_inspect_document", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        payload = result if isinstance(result, dict) else {}
        objects = [
            DocumentObjectInfo(**obj_entry)
            for obj_entry in (payload.get("objects") or [])
        ]
        return InspectDocumentResult(
            document_id=params.document_id,
            object_count=payload.get("object_count", len(objects)),
            root_objects=payload.get("root_objects", []),
            objects=objects,
        )

    # ------------------------------------------------------------------
    # validate_document
    # ------------------------------------------------------------------
    @server.tool(
        name="validate_document",
        title="Validate document",
        description=(
            "Validate the geometry of all objects in a document.  Returns "
            "per-object results indicating whether each object is a valid "
            "Solid with positive volume, plus an overall ``all_valid`` flag. "
            "Use after modifying parameters or before exporting STEP."
        ),
        structured_output=True,
    )
    def validate_doc_tool(params: ValidateDocParams) -> ValidationResult:
        """Validate the document and return structured results."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "validate", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        objects = result.get("objects", [])
        obj_dicts = []
        for obj_result in objects:
            d = {
                "name": obj_result.get("name", ""),
                "type": obj_result.get("type", ""),
                "valid": obj_result.get("valid", False),
                "errors": obj_result.get("errors", []),
            }
            obj_dicts.append(d)

        all_valid = result.get("all_valid", False)
        return ValidationResult(
            document_id=params.document_id,
            all_valid=all_valid,
            objects=obj_dicts,
        )

    # ------------------------------------------------------------------
    # save_document
    # ------------------------------------------------------------------
    @server.tool(
        name="save_document",
        title="Save document",
        description=(
            "Explicitly save the current document atomically.  This is "
            "equivalent to the auto-save that happens after create_box/create_cylinder/"
            "set_parameter, but can be called independently.  After a "
            "successful save the document's metadata revision is incremented."
        ),
        structured_output=True,
    )
    def save_document_tool(params: SaveDocumentParams) -> SaveDocumentResult:
        """Save the document and return its persisted path and prior metadata."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "save_document", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SaveDocumentResult(
            document_id=result["document_id"],
            saved_path=result["saved_path"],
            revision=result.get("revision"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # validate_reopen
    # ------------------------------------------------------------------
    @server.tool(
        name="validate_reopen",
        title="Validate document reopen",
        description=(
            "Verify a document survives save, close and reopen.  The document "
            "is opened, its inspectable state (object identities, types, "
            "dependency relationships, geometry validity, Body.Tip and "
            "parametric properties) is snapshotted, then it is closed and "
            "reopened from the persisted ``.fcstd`` path and the state is "
            "compared.  Returns a structured report listing checks passed and "
            "any failures.  Does not modify the on-disk artifact."
        ),
        structured_output=True,
    )
    def validate_reopen_tool(params: ValidateReopenParams) -> ValidateReopenResult:
        """Validate that a document survives save, close and reopen."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "validate_reopen", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return ValidateReopenResult(
            document_id=params.document_id,
            checks=result.get("checks", []),
            all_passed=result.get("all_passed", False),
            failures=result.get("failures", []),
            object_count=result.get("object_count", 0),
            before_object_count=result.get("before_object_count", 0),
            after_object_count=result.get("after_object_count", 0),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # delete_object
    # ------------------------------------------------------------------
    @server.tool(
        name="delete_object",
        title="Delete object",
        description=(
            "Delete an object from the workspace document.  If the object is a "
            "PartDesign::Body, its Group members are removed first so no geometry "
            "is orphaned.  The document is recomputed, saved atomically, and its "
            "revision is bumped."
        ),
        structured_output=True,
    )
    def delete_object_tool(params: DeleteObjectParams) -> dict[str, Any]:
        """Delete an object and return deletion info."""
        validate_direct_request("delete_object", params.model_dump())
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "delete_object", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return result

    # ------------------------------------------------------------------
    # export_step
    # ------------------------------------------------------------------
    @server.tool(
        name="export_step",
        title="Export STEP",
        description=(
            "Export selected objects from a document to STEP format.  If "
            "\"object_names\" are provided, only those objects are exported; "
            "otherwise all Part objects in the document are exported.  The "
            "default output path is ``<workspace>/<document_id>.step``, but "
            "a custom path may be supplied (must remain within the controlled "
            "workspace)."
        ),
        structured_output=True,
    )
    def export_step_tool(params: ExportStepParams) -> StepExportResult:
        """Export to STEP and return result."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_names": params.object_names,
            "step_path": params.step_path,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "export_step", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return StepExportResult(
            document_id=params.document_id,
            step_path=result.get("step_path", ""),
            exported_count=result.get("exported_count", 0),
            success=result.get("success", True),
        )

    # ------------------------------------------------------------------
    # boolean_cut
    # ------------------------------------------------------------------
    @server.tool(
        name="boolean_cut",
        title="Boolean cut",
        description=(
            "Subtract one existing Part shape from another using FreeCAD's "
            "native Part Boolean cut.  *base_object* is retained and "
            "*tool_object* is subtracted from it.  The operation creates a "
            "separate result object (named *result_name*, default 'Cut1') and "
            "leaves both source objects unchanged.  Both objects must exist in "
            "*document_id* and have valid Solid shapes; identical names, "
            "invalid/empty shapes and empty cut results are reported as "
            "structured errors.  The document is locked exclusively during the "
            "operation and saved atomically."
        ),
        structured_output=True,
    )
    def boolean_cut_tool(params: BooleanCutParams) -> BooleanCutResult:
        """Subtract *tool_object* from *base_object* and return result info."""
        validate_direct_request("boolean_cut", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "base_object": params.base_object,
            "tool_object": params.tool_object,
            "result_name": params.result_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "boolean_cut", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return BooleanCutResult(
            document_id=params.document_id,
            object_name=result.get("object_name", ""),
            base_object=result.get("base_object", params.base_object),
            tool_object=result.get("tool_object", params.tool_object),
            type=result.get("type", "Part::Feature"),
            shape_type=result.get("shape_type", ""),
            volume=result.get("volume", 0.0),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
        )

    # ------------------------------------------------------------------
    # boolean_fuse
    # ------------------------------------------------------------------
    @server.tool(
        name="boolean_fuse",
        title="Boolean fuse",
        description=(
            "Fuse (union) two existing Part shapes using FreeCAD's native "
            "Part Boolean fuse.  Both objects are retained and a separate "
            "result object (named *result_name*, default 'Fuse1') is created. "
            "Both objects must exist in *document_id* and have valid Solid "
            "shapes; identical names, invalid/empty shapes and empty fuse "
            "results are reported as structured errors.  The document is "
            "locked exclusively during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def boolean_fuse_tool(params: BooleanFuseParams) -> BooleanFuseResult:
        """Fuse *base_object* with *tool_object* and return result info."""
        validate_direct_request("boolean_fuse", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "base_object": params.base_object,
            "tool_object": params.tool_object,
            "result_name": params.result_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "boolean_fuse", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return BooleanFuseResult(
            document_id=params.document_id,
            object_name=result.get("object_name", ""),
            base_object=result.get("base_object", params.base_object),
            tool_object=result.get("tool_object", params.tool_object),
            type=result.get("type", "Part::Feature"),
            shape_type=result.get("shape_type", ""),
            volume=result.get("volume", 0.0),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
        )

    # ------------------------------------------------------------------
    # boolean_common
    # ------------------------------------------------------------------
    @server.tool(
        name="boolean_common",
        title="Boolean common",
        description=(
            "Intersect (common) two existing Part shapes using FreeCAD's "
            "native Part Boolean common.  Both objects are retained and a "
            "separate result object (named *result_name*, default 'Common1') "
            "is created.  Both objects must exist in *document_id* and have "
            "valid Solid shapes; identical names, invalid/empty shapes and "
            "empty common results are reported as structured errors.  The "
            "document is locked exclusively during the operation and saved "
            "atomically."
        ),
        structured_output=True,
    )
    def boolean_common_tool(params: BooleanCommonParams) -> BooleanCommonResult:
        """Intersect *base_object* with *tool_object* and return result info."""
        validate_direct_request("boolean_common", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "base_object": params.base_object,
            "tool_object": params.tool_object,
            "result_name": params.result_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "boolean_common", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return BooleanCommonResult(
            document_id=params.document_id,
            object_name=result.get("object_name", ""),
            base_object=result.get("base_object", params.base_object),
            tool_object=result.get("tool_object", params.tool_object),
            type=result.get("type", "Part::Feature"),
            shape_type=result.get("shape_type", ""),
            volume=result.get("volume", 0.0),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
        )

    # ------------------------------------------------------------------
    # create_sketch
    # ------------------------------------------------------------------
    @server.tool(
        name="create_sketch",
        title="Create sketch",
        description=(
            "Add a Sketcher::SketchObject to an existing document.  The sketch "
            "lies on the XY plane and starts empty; use ``sketch_add_rectangle`` "
            "or ``sketch_add_circle`` to add editable Sketcher geometry.  The "
            "document is locked exclusively during the operation and saved "
            "atomically."
        ),
        structured_output=True,
    )
    def create_sketch_tool(params: CreateSketchParams) -> CreateSketchResult:
        """Create a sketch and return its info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "workspace": params.workspace or "",
        }
        if params.body_name is not None:
            bridge_params["body_name"] = params.body_name
        if params.principal_plane is not None:
            bridge_params["principal_plane"] = params.principal_plane
        if params.local_offset is not None:
            bridge_params["local_offset"] = params.local_offset
        result = _run_bridge_op(bridge, "create_sketch", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return CreateSketchResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            type=result.get("type", "Sketcher::SketchObject"),
            plane=result.get("plane", "XY"),
            edges=result.get("edges", 0),
            placement=result.get("placement"),
        )

    # ------------------------------------------------------------------
    # create_body
    # ------------------------------------------------------------------
    @server.tool(
        name="create_body",
        title="Create a PartDesign Body",
        description=(
            "Create a native PartDesign::Body in an existing document.  The "
            "Body is the container for PartDesign features such as Pad, Pocket, "
            "and sketches.  A Body with the same name must not already exist; "
            "object names are unique within a FreeCAD document.  The document "
            "is locked exclusively during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def create_body_tool(params: CreateBodyParams) -> CreateBodyResult:
        """Create a Body and return its info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "create_body", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return CreateBodyResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            type=result.get("type", "PartDesign::Body"),
            features=result.get("features", 0),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # sketch_add_rectangle
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_rectangle",
        title="Add rectangle to sketch",
        description=(
            "Add four connected line segments forming a rectangle to an "
            "existing Sketcher::SketchObject.  The rectangle lies on the "
            "sketch XY plane (Z = 0), counter-clockwise from the lower-left "
            "corner (*x*, *y*).  *width* and *height* must be positive "
            "numbers (millimetres).  No constraints are added, so the "
            "geometry stays editable.  The document is locked exclusively "
            "during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def sketch_add_rectangle_tool(params: SketchAddRectangleParams) -> SketchAddRectangleResult:
        """Add a rectangle to a sketch and return its info."""
        # Manual finite-number / positive-dimension check before delegating.
        validate_direct_request("sketch_add_rectangle", params.model_dump())
        for name, value in (
            ("x", params.x),
            ("y", params.y),
            ("width", params.width),
            ("height", params.height),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "x": params.x,
            "y": params.y,
            "width": params.width,
            "height": params.height,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_rectangle", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddRectangleResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            x=result.get("x", params.x),
            y=result.get("y", params.y),
            width=result.get("width", params.width),
            height=result.get("height", params.height),
            edges_added=result.get("edges_added", 4),
            total_edges=result.get("total_edges"),
        )

    # ------------------------------------------------------------------
    # sketch_add_circle
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_circle",
        title="Add circle to sketch",
        description=(
            "Add a proper Sketcher circle geometry to an existing "
            "Sketcher::SketchObject.  The circle lies on the sketch XY plane "
            "(Z = 0) at (*center_x*, *center_y*) with *radius*.  *radius* "
            "must be a positive number (millimetres).  No constraints are "
            "added, so the geometry stays editable.  The document is locked "
            "exclusively during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def sketch_add_circle_tool(params: SketchAddCircleParams) -> SketchAddCircleResult:
        """Add a circle to a sketch and return its info."""
        validate_direct_request("sketch_add_circle", params.model_dump())
        for name, value in (("center_x", params.center_x), ("center_y", params.center_y), ("radius", params.radius)):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "center_x": params.center_x,
            "center_y": params.center_y,
            "radius": params.radius,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_circle", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddCircleResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            center_x=result.get("center_x", params.center_x),
            center_y=result.get("center_y", params.center_y),
            radius=result.get("radius", params.radius),
            edges_added=result.get("edges_added", 1),
            total_edges=result.get("total_edges"),
        )

# ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # sketch_add_triangle
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_triangle",
        title="Add triangle to sketch",
        description=(
            "Add three connected line segments forming a triangle to an "
            "existing Sketcher::SketchObject.  The triangle sides lie on the "
            "sketch XY plane (Z = 0) and share endpoints so the geometry is "
            "closed and topologically connected.  Vertex order is preserved. "
            "Coordinates must be finite and the three vertices must not be "
            "collinear (zero signed area).  No constraints are added, so the "
            "geometry stays editable.  The document is locked exclusively "
            "during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def sketch_add_triangle_tool(params: SketchAddTriangleParams) -> SketchAddTriangleResult:
        """Add a triangle to a sketch and return its info."""
        validate_direct_request("sketch_add_triangle", params.model_dump())
        for name, value in (
            ("x1", params.x1),
            ("y1", params.y1),
            ("x2", params.x2),
            ("y2", params.y2),
            ("x3", params.x3),
            ("y3", params.y3),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "x1": params.x1,
            "y1": params.y1,
            "x2": params.x2,
            "y2": params.y2,
            "x3": params.x3,
            "y3": params.y3,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_triangle", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddTriangleResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            x1=result.get("x1", params.x1),
            y1=result.get("y1", params.y1),
            x2=result.get("x2", params.x2),
            y2=result.get("y2", params.y2),
            x3=result.get("x3", params.x3),
            y3=result.get("y3", params.y3),
            edges_added=result.get("edges_added", 3),
            total_edges=result.get("total_edges"),
        )

    # ------------------------------------------------------------------
    # sketch_add_ellipse
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_ellipse",
        title="Add ellipse to sketch",
        description=(
            "Add a single axis-aligned ellipse geometry to an existing "
            "Sketcher::SketchObject.  The ellipse centre lies on the sketch "
            "XY plane (Z = 0) at (*center_x*, *center_y*) with *major_radius* "
            "and *minor_radius*.  Both radii must be positive numbers "
            "(millimetres).  The major axis is aligned with the sketch X "
            "direction and the minor axis with the sketch Y direction.  No "
            "constraints are added, so the geometry stays editable.  The "
            "document is locked exclusively during the operation and saved "
            "atomically."
        ),
        structured_output=True,
    )
    def sketch_add_ellipse_tool(params: SketchAddEllipseParams) -> SketchAddEllipseResult:
        """Add an ellipse to a sketch and return its info."""
        validate_direct_request("sketch_add_ellipse", params.model_dump())
        for name, value in (
            ("center_x", params.center_x),
            ("center_y", params.center_y),
            ("major_radius", params.major_radius),
            ("minor_radius", params.minor_radius),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "center_x": params.center_x,
            "center_y": params.center_y,
            "major_radius": params.major_radius,
            "minor_radius": params.minor_radius,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_ellipse", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddEllipseResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            center_x=result.get("center_x", params.center_x),
            center_y=result.get("center_y", params.center_y),
            major_radius=result.get("major_radius", params.major_radius),
            minor_radius=result.get("minor_radius", params.minor_radius),
            edges_added=result.get("edges_added", 1),
            total_edges=result.get("total_edges"),
        )

    # ------------------------------------------------------------------
    # sketch_add_regular_polygon
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_regular_polygon",
        title="Add regular polygon to sketch",
        description=(
            "Add a regular polygon to an existing Sketcher::SketchObject.  "
            "Vertices lie on a circle centred at (*center_x*, *center_y*) on "
            "the sketch XY plane (Z = 0) with the given *radius* (circumradius).  "
            "Consecutive vertices are connected by line segments and the last "
            "vertex closes back to the first.  *rotation_deg* rotates the first "
            "vertex counter-clockwise from the positive X axis.  *sides* must "
            "be at least 3 and at most MAX_POLYGON_SIDES.  No constraints are "
            "added, so the geometry stays editable.  The document is locked "
            "exclusively during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def sketch_add_regular_polygon_tool(params: SketchAddRegularPolygonParams) -> SketchAddRegularPolygonResult:
        """Add a regular polygon to a sketch and return its info."""
        validate_direct_request("sketch_add_regular_polygon", params.model_dump())
        for name, value in (
            ("center_x", params.center_x),
            ("center_y", params.center_y),
            ("radius", params.radius),
            ("rotation_deg", params.rotation_deg),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "center_x": params.center_x,
            "center_y": params.center_y,
            "radius": params.radius,
            "sides": params.sides,
            "rotation_deg": params.rotation_deg,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_regular_polygon", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddRegularPolygonResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            center_x=result.get("center_x", params.center_x),
            center_y=result.get("center_y", params.center_y),
            radius=result.get("radius", params.radius),
            sides=result.get("sides", params.sides),
            rotation_deg=result.get("rotation_deg", params.rotation_deg),
            edges_added=result.get("edges_added", params.sides),
            total_edges=result.get("total_edges"),
        )

    # ------------------------------------------------------------------
    # sketch_add_polygon
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_polygon",
        title="Add custom polygon to sketch",
        description=(
            "Add a custom polygon from ordered vertices to an existing "
            "Sketcher::SketchObject.  Each vertex is connected to the next "
            "and the last back to the first via line segments on the sketch "
            "XY plane (Z = 0).  Vertex order is preserved; no reordering or "
            "repair is performed.  At least 3 vertices are required; "
            "consecutive duplicates, a repeated final vertex equal to the "
            "first, and zero-area polygons are rejected.  Self-intersection "
            "is not validated.  No constraints are added.  The document is "
            "locked exclusively during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def sketch_add_polygon_tool(params: SketchAddPolygonParams) -> SketchAddPolygonResult:
        """Add a custom polygon to a sketch and return its info."""
        validate_direct_request("sketch_add_polygon", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "vertices": params.vertices,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_polygon", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddPolygonResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            edges_added=result.get("edges_added", len(params.vertices)),
            total_edges=result.get("total_edges"),
        )

    # ------------------------------------------------------------------
    # inspect_sketch
    # ------------------------------------------------------------------
    @server.tool(
        name="inspect_sketch",
        title="Inspect sketch",
        description=(
            "Inspect an existing Sketcher::SketchObject and return structured "
            "information about its geometry (read-only).  For each geometry "
            "reports its index, type, relevant parameters (line endpoints, "
            "circle center/radius, ellipse center/radii/directions), "
            "construction status, and coordinates in the sketch-local XY "
            "plane.  Also reports geometry count, constraint count, and "
            "sketch placement if available.  Does not modify the document."
        ),
        structured_output=True,
    )
    def inspect_sketch_tool(params: InspectSketchParams) -> InspectSketchResult:
        """Inspect a sketch and return its geometry information."""
        validate_direct_request("inspect_sketch", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "inspect_sketch", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return InspectSketchResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            type=result.get("type", "Sketcher::SketchObject"),
            geometry_count=result.get("geometry_count", 0),
            constraint_count=result.get("constraint_count"),
            constraints=result.get("constraints", []),
            geometries=result.get("geometries", []),
            placement=result.get("placement", {}),
            fully_constrained=result.get("fully_constrained"),
            degrees_of_freedom=result.get("degrees_of_freedom"),
        )

    # ------------------------------------------------------------------
    # inspect_sketch_profiles
    # ------------------------------------------------------------------
    @server.tool(
        name="inspect_sketch_profiles",
        title="Inspect sketch profiles",
        description=(
            "Inspect closed/open profiles (wires and faces) in an existing "
            "Sketcher::SketchObject using the native FreeCAD Sketch.Shape. "
            "Returns per-profile details (index, type, subelement, closed, "
            "valid, geometry_indices) and a count of usable profiles. "
            "Read-only; does not modify the document."
        ),
        structured_output=True,
    )
    def inspect_sketch_profiles_tool(params: InspectSketchProfilesParams) -> InspectSketchProfilesResult:
        """Inspect profiles in a sketch and return structured profile info."""
        validate_direct_request("inspect_sketch_profiles", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "inspect_sketch_profiles", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return InspectSketchProfilesResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_count=result.get("geometry_count", 0),
            profile_count=result.get("profile_count", 0),
            usable_profile_count=result.get("usable_profile_count", 0),
            profiles=result.get("profiles", []),
        )

    # ------------------------------------------------------------------
    # select_sketch_profile
    # ------------------------------------------------------------------
    @server.tool(
        name="select_sketch_profile",
        title="Select sketch profile",
        description=(
            "Validate and select a specific profile in an existing "
            "Sketcher::SketchObject.  Confirms the requested profile index "
            "refers to a valid, closed profile and returns its subelement "
            "reference (e.g. 'Face1', 'Wire1') suitable for downstream "
            "operations such as Pad ProfileFace.  Read-only; does not modify "
            "the document."
        ),
        structured_output=True,
    )
    def select_sketch_profile_tool(params: SelectSketchProfileParams) -> SelectSketchProfileResult:
        """Select a profile in a sketch and return its validated reference."""
        validate_direct_request("select_sketch_profile", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "profile_index": params.profile_index,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "select_sketch_profile", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SelectSketchProfileResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            profile_index=result.get("profile_index", params.profile_index),
            subelement=result.get("subelement", ""),
            type=result.get("type", ""),
            closed=result.get("closed", False),
            valid=result.get("valid", False),
            geometry_indices=result.get("geometry_indices", []),
            usable=result.get("usable", False),
        )

    # ------------------------------------------------------------------
    # sketch_add_constraint
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_constraint",
        title="Add constraint to sketch",
        description=(
            "Add a verified Sketcher constraint to an existing "
            "Sketcher::SketchObject. Supported constraint types: Horizontal, "
            "Vertical, Distance, Radius, Diameter, Angle. The document is "
            "locked exclusively during the operation, recomputed, saved "
            "atomically, and its revision is bumped. Does not support "
            "Coincident or other unverified constraint types."
        ),
        structured_output=True,
    )
    def sketch_add_constraint_tool(params: SketchAddConstraintParams) -> SketchAddConstraintResult:
        """Add a constraint to a sketch and return its info."""
        validate_direct_request("sketch_add_constraint", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "constraint_type": params.constraint_type,
            "first_geometry_index": params.first_geometry_index,
            "workspace": params.workspace or "",
        }
        if params.second_geometry_index is not None:
            bridge_params["second_geometry_index"] = params.second_geometry_index
        if params.value is not None:
            bridge_params["value"] = params.value
        if params.name is not None:
            bridge_params["name"] = params.name
        result = _run_bridge_op(bridge, "sketch_add_constraint", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddConstraintResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            constraint_type=result.get("constraint_type", params.constraint_type),
            constraint_index=result.get("constraint_index", -1),
            constraint=result.get("constraint", {}),
            constraint_count=result.get("constraint_count", 0),
            fully_constrained=result.get("fully_constrained"),
            degrees_of_freedom=result.get("degrees_of_freedom"),
            recompute_ok=result.get("recompute_ok"),
            solver_status=result.get("solver_status"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # sketch_delete_constraint
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_delete_constraint",
        title="Delete constraint from sketch",
        description=(
            "Delete one constraint from an existing Sketcher::SketchObject "
            "by its zero-based constraint index.  The deleted constraint's "
            "details are captured before removal.  The document is locked "
            "exclusively during the operation, recomputed, saved atomically, "
            "and its revision is bumped.  Deleting a constraint may invalidate "
            "downstream features that depended on it; solver state is reported "
            "after deletion so callers can assess impact."
        ),
        structured_output=True,
    )
    def sketch_delete_constraint_tool(params: SketchDeleteConstraintParams) -> SketchDeleteConstraintResult:
        """Delete a constraint from a sketch and return its info."""
        validate_direct_request("sketch_delete_constraint", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "constraint_index": params.constraint_index,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_delete_constraint", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchDeleteConstraintResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            deleted_constraint_index=result.get("deleted_constraint_index", params.constraint_index),
            deleted_constraint=result.get("deleted_constraint", {}),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
            fully_constrained=result.get("fully_constrained"),
            degrees_of_freedom=result.get("degrees_of_freedom"),
            recompute_ok=result.get("recompute_ok"),
            solver_status=result.get("solver_status"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_constraint
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_constraint",
        title="Edit constraint in sketch",
        description=(
            "Edit an existing constraint in a Sketcher::SketchObject by its "
            "zero-based constraint index.  Since FreeCAD 1.1.4 constraint "
            "``Type`` and ``Value`` are read-only, editing is implemented as "
            "delete + recreate with rollback: the original constraint is "
            "captured before deletion, the replacement is validated before "
            "mutation, and if replacement creation fails the original is "
            "restored.  Supported constraint types: Horizontal, Vertical, "
            "Distance, Radius, Diameter, Angle.  Does not support Coincident "
            "or other unverified constraint types."
        ),
        structured_output=True,
    )
    def sketch_edit_constraint_tool(params: SketchEditConstraintParams) -> SketchEditConstraintResult:
        """Edit a constraint in a sketch and return before/after info."""
        validate_direct_request("sketch_edit_constraint", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "constraint_index": params.constraint_index,
            "constraint_type": params.constraint_type,
            "first_geometry_index": params.first_geometry_index,
            "workspace": params.workspace or "",
        }
        if params.second_geometry_index is not None:
            bridge_params["second_geometry_index"] = params.second_geometry_index
        if params.value is not None:
            bridge_params["value"] = params.value
        if params.name is not None:
            bridge_params["name"] = params.name
        result = _run_bridge_op(bridge, "sketch_edit_constraint", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditConstraintResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            edited_constraint_index=result.get("edited_constraint_index", params.constraint_index),
            constraint_before=result.get("constraint_before", {}),
            constraint_after=result.get("constraint_after", {}),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
            fully_constrained=result.get("fully_constrained"),
            degrees_of_freedom=result.get("degrees_of_freedom"),
            recompute_ok=result.get("recompute_ok"),
            solver_status=result.get("solver_status"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # sketch_delete_geometry
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_delete_geometry",
        title="Delete geometry from sketch",
        description=(
            "Delete one geometry element from an existing Sketcher::SketchObject "
            "by its zero-based geometry index.  The document is locked "
            "exclusively during the operation, recomputed, saved atomically, "
            "and its revision is bumped.  FreeCAD automatically removes any "
            "constraints that referenced the deleted geometry."
        ),
        structured_output=True,
    )
    def sketch_delete_geometry_tool(params: SketchDeleteGeometryParams) -> SketchDeleteGeometryResult:
        """Delete geometry from a sketch and return its info."""
        validate_direct_request("sketch_delete_geometry", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_delete_geometry", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchDeleteGeometryResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            deleted_index=result.get("deleted_index", params.geometry_index),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_line
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_line",
        title="Edit line geometry in sketch",
        description=(
            "Edit an existing line geometry in a Sketcher::SketchObject by its "
            "zero-based geometry index.  Validates that the geometry is a line "
            "segment, that all coordinates are finite and non-degenerate, and "
            "that no constraints reference the geometry being edited.  The "
            "document is locked exclusively during the operation, recomputed, "
            "saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_line_tool(params: SketchEditLineParams) -> SketchEditLineResult:
        """Edit line geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_line", params.model_dump())
        for name, value in (
            ("start_x", params.start_x),
            ("start_y", params.start_y),
            ("end_x", params.end_x),
            ("end_y", params.end_y),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "start_x": params.start_x,
            "start_y": params.start_y,
            "end_x": params.end_x,
            "end_y": params.end_y,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_line", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditLineResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            start_x=result.get("start_x", params.start_x),
            start_y=result.get("start_y", params.start_y),
            end_x=result.get("end_x", params.end_x),
            end_y=result.get("end_y", params.end_y),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_circle
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_circle",
        title="Edit circle geometry in sketch",
        description=(
            "Edit an existing circle geometry in a Sketcher::SketchObject by its "
            "zero-based geometry index.  Validates that the geometry is a circle, "
            "that all coordinates and radius are finite with radius > 0, and that "
            "no constraints reference the geometry being edited.  The document is "
            "locked exclusively during the operation, recomputed, saved atomically, "
            "and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_circle_tool(params: SketchEditCircleParams) -> SketchEditCircleResult:
        """Edit circle geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_circle", params.model_dump())
        for name, value in (("center_x", params.center_x), ("center_y", params.center_y), ("radius", params.radius)):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "center_x": params.center_x,
            "center_y": params.center_y,
            "radius": params.radius,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_circle", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditCircleResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            center_x=result.get("center_x", params.center_x),
            center_y=result.get("center_y", params.center_y),
            radius=result.get("radius", params.radius),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_ellipse
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_ellipse",
        title="Edit ellipse geometry in sketch",
        description=(
            "Edit an existing ellipse geometry in a Sketcher::SketchObject by its "
            "zero-based geometry index.  *major_radius* and *minor_radius* are "
            "semi-axis lengths (millimetres); both must be positive and "
            "major_radius must be >= minor_radius.  Validates that the geometry "
            "is an ellipse, that all values are finite, and that no constraints "
            "reference the geometry being edited.  *rotation_deg* rotates the "
            "major axis counter-clockwise from the sketch +X direction "
            "(degrees; default 0 = axis-aligned).  The document is locked "
            "exclusively during the operation, recomputed, saved atomically, "
            "and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_ellipse_tool(params: SketchEditEllipseParams) -> SketchEditEllipseResult:
        """Edit ellipse geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_ellipse", params.model_dump())
        for name, value in (
            ("center_x", params.center_x),
            ("center_y", params.center_y),
            ("major_radius", params.major_radius),
            ("minor_radius", params.minor_radius),
            ("rotation_deg", params.rotation_deg),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "center_x": params.center_x,
            "center_y": params.center_y,
            "major_radius": params.major_radius,
            "minor_radius": params.minor_radius,
            "rotation_deg": params.rotation_deg,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_ellipse", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditEllipseResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            center_x=result.get("center_x", params.center_x),
            center_y=result.get("center_y", params.center_y),
            major_radius=result.get("major_radius", params.major_radius),
            minor_radius=result.get("minor_radius", params.minor_radius),
            rotation_deg=result.get("rotation_deg", params.rotation_deg),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_rectangle
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_rectangle",
        title="Edit rectangle geometry in sketch",
        description=(
            "Edit an existing rectangle (four connected LineSegment geometries) "
            "in a Sketcher::SketchObject.  *geometry_index* is the index of the "
            "first line of the rectangle; the rectangle occupies four consecutive "
            "geometry slots.  *x*, *y* are the new lower-left corner before "
            "rotation, and *width*, *height* are positive dimensions "
            "(millimetres).  *rotation_deg* rotates the rectangle around its "
            "centre (degrees; default 0 = axis-aligned).  Validates that the "
            "four geometries actually form a connected rectangle, that all values "
            "are finite, and that no constraints reference the geometry being "
            "edited.  The document is locked exclusively during the operation, "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_rectangle_tool(params: SketchEditRectangleParams) -> SketchEditRectangleResult:
        """Edit rectangle geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_rectangle", params.model_dump())
        for name, value in (
            ("x", params.x),
            ("y", params.y),
            ("width", params.width),
            ("height", params.height),
            ("rotation_deg", params.rotation_deg),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "x": params.x,
            "y": params.y,
            "width": params.width,
            "height": params.height,
            "rotation_deg": params.rotation_deg,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_rectangle", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditRectangleResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            x=result.get("x", params.x),
            y=result.get("y", params.y),
            width=result.get("width", params.width),
            height=result.get("height", params.height),
            rotation_deg=result.get("rotation_deg", params.rotation_deg),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_triangle
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_triangle",
        title="Edit triangle geometry in sketch",
        description=(
            "Edit an existing triangle (three connected LineSegment geometries) "
            "in a Sketcher::SketchObject.  *geometry_index* is the index of the "
            "first line of the triangle; the triangle occupies three consecutive "
            "geometry slots.  *vertices* is a list of exactly three ordered "
            "{x, y} vertices in millimetres; vertex ordering is preserved and the "
            "three segments connect vertex 0->1, 1->2, and 2->0 (closing back to "
            "the start).  Validates that the three geometries actually form a "
            "connected, non-degenerate triangle, that all coordinates are finite, "
            "and that no constraints reference the geometry being edited.  The "
            "document is locked exclusively during the operation, recomputed, "
            "saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_triangle_tool(params: SketchEditTriangleParams) -> SketchEditTriangleResult:
        """Edit triangle geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_triangle", params.model_dump())
        for i, v in enumerate(params.vertices):
            if not isinstance(v, dict) or "x" not in v or "y" not in v:
                raise ValueError(f"vertices[{i}] must be an object with 'x' and 'y' keys.")
            for name in ("x", "y"):
                if math.isnan(v[name]) or math.isinf(v[name]):
                    raise ValueError(f"vertices[{i}].{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "vertices": params.vertices,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_triangle", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditTriangleResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            vertices=result.get("vertices", params.vertices),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_regular_polygon
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_regular_polygon",
        title="Edit regular polygon geometry in sketch",
        description=(
            "Edit an existing regular polygon (``sides`` connected LineSegment "
            "geometries) in a Sketcher::SketchObject.  *geometry_index* is the "
            "index of the first line of the polygon; the polygon occupies "
            "*sides* consecutive geometry slots.  Vertices lie on a circle "
            "centred at *center_x*, *center_y* with *radius* circumradius, and "
            "*rotation_deg* rotates the first vertex counter-clockwise from +X, "
            "matching sketch_add_regular_polygon exactly.  Validates that the "
            "selected geometries form a regular polygon (equal edge lengths, "
            "equal distance from centre, connected closed loop, non-degenerate), "
            "that all values are finite, and that no constraints reference the "
            "geometry being edited.  The document is locked exclusively during "
            "the operation, recomputed, saved atomically, and its revision is "
            "bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_regular_polygon_tool(params: SketchEditRegularPolygonParams) -> SketchEditRegularPolygonResult:
        """Edit regular polygon geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_regular_polygon", params.model_dump())
        for name, value in (
            ("center_x", params.center_x),
            ("center_y", params.center_y),
            ("radius", params.radius),
            ("rotation_deg", params.rotation_deg),
        ):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "center_x": params.center_x,
            "center_y": params.center_y,
            "radius": params.radius,
            "sides": params.sides,
            "rotation_deg": params.rotation_deg,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_regular_polygon", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditRegularPolygonResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            center_x=result.get("center_x", params.center_x),
            center_y=result.get("center_y", params.center_y),
            radius=result.get("radius", params.radius),
            sides=result.get("sides", params.sides),
            rotation_deg=result.get("rotation_deg", params.rotation_deg),
            vertices=result.get("vertices", []),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_edit_polygon
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_edit_polygon",
        title="Edit polygon geometry in sketch",
        description=(
            "Edit an existing custom polygon (connected LineSegment geometries) "
            "in a Sketcher::SketchObject.  *geometry_index* is the index of the "
            "first line of the polygon; the polygon occupies "
            "len(vertices) consecutive geometry slots.  The number of supplied "
            "vertices must match the existing polygon's number of edges.  Vertex "
            "ordering is preserved; no reordering or repair is performed.  The "
            "final edge connects the last vertex back to the first (closed "
            "loop).  Validates that the selected geometries form a valid closed "
            "polygon, that all coordinates are finite, and that no constraints "
            "reference the geometry being edited.  The document is locked "
            "exclusively during the operation, recomputed, saved atomically, "
            "and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_edit_polygon_tool(params: SketchEditPolygonParams) -> SketchEditPolygonResult:
        """Edit polygon geometry in a sketch and return its info."""
        validate_direct_request("sketch_edit_polygon", params.model_dump())
        for i, v in enumerate(params.vertices):
            if not isinstance(v, dict) or "x" not in v or "y" not in v:
                raise ValueError(f"vertices[{i}] must be an object with 'x' and 'y' keys.")
            for name in ("x", "y"):
                if math.isnan(v[name]) or math.isinf(v[name]):
                    raise ValueError(f"vertices[{i}].{name} must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "geometry_index": params.geometry_index,
            "vertices": params.vertices,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_edit_polygon", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchEditPolygonResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            geometry_index=result.get("geometry_index", params.geometry_index),
            vertices=result.get("vertices", params.vertices),
            geometry_count=result.get("geometry_count", 0),
            constraint_count_before=result.get("constraint_count_before"),
            constraint_count_after=result.get("constraint_count_after"),
        )

    # ------------------------------------------------------------------
    # sketch_pad
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_pad",
        title="Create a PartDesign Pad from a sketch",
        description=(
            "Create a native PartDesign::Pad that extrudes an existing "
            "Sketcher::SketchObject into a 3D solid.  A PartDesign::Body is "
            "created if the sketch is not already inside one; otherwise the "
            "existing Body is reused.  The sketch is added to the Body via "
            "body.addObject(sketch), preserving its identity, geometry, and "
            "parametric editability.  The Pad profile is set to the sketch, "
            "and *length* and *reversed* are applied.  An optional *profile* "
            "names a closed wire subelement (e.g. 'Wire1') to use as the "
            "profile instead of the entire sketch.  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_pad_tool(params: SketchPadParams) -> SketchPadResult:
        """Create a PartDesign Pad from a sketch and return its info."""
        validate_direct_request("sketch_pad", params.model_dump())
        if math.isnan(params.length) or math.isinf(params.length):
            raise ValueError("length must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "length": params.length,
            "reversed": params.reversed,
            "pad_name": params.pad_name,
            "body_name": params.body_name,
            "profile": params.profile,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_pad", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchPadResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            body_name=result.get("body_name", params.body_name),
            pad_name=result.get("pad_name", params.pad_name),
            profile_name=result.get("profile_name", params.sketch_name),
            length=result.get("length", params.length),
            reversed=result.get("reversed", params.reversed),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_pocket
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_pocket",
        title="Create a PartDesign Pocket from a sketch",
        description=(
            "Create a native PartDesign::Pocket that cuts an existing "
            "Sketcher::SketchObject out of a solid in a PartDesign::Body. "
            "The sketch must already belong to a Body, or the document must "
            "contain exactly one (unambiguous) Body.  A new Body is never "
            "silently created for a Pocket -- a Pocket requires an existing "
            "solid feature to cut from.  The Pocket profile is set to the "
            "sketch, and *length* and *reversed* are applied.  An optional "
            "*profile* names a closed wire subelement (e.g. 'Wire1') to use "
            "as the profile instead of the entire sketch.  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_pocket_tool(params: SketchPocketParams) -> SketchPocketResult:
        """Create a PartDesign Pocket from a sketch and return its info."""
        validate_direct_request("sketch_pocket", params.model_dump())
        if math.isnan(params.length) or math.isinf(params.length):
            raise ValueError("length must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "length": params.length,
            "reversed": params.reversed,
            "pocket_name": params.pocket_name,
            "body_name": params.body_name,
            "profile": params.profile,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_pocket", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchPocketResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            body_name=result.get("body_name", params.body_name),
            pocket_name=result.get("pocket_name", params.pocket_name),
            profile_name=result.get("profile_name", params.sketch_name),
            length=result.get("length", params.length),
            reversed=result.get("reversed", params.reversed),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_attach_support
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_attach_support",
        title="Attach a sketch to a support face",
        description=(
            "Attach an existing Sketcher::SketchObject to a support object's "
            "planar face using FreeCAD's native AttachmentSupport / MapMode "
            "mechanism.  Only MapMode 'FlatFace' is verified for FreeCAD 1.1.4. "
            "The support subelement must be a face of the support object.  The "
            "document is locked exclusively during the operation, recomputed, "
            "saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_attach_support_tool(params: SketchAttachSupportParams) -> SketchAttachSupportResult:
        """Attach a sketch to a support face and return its info."""
        validate_direct_request("sketch_attach_support", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "support_object_name": params.support_object_name,
            "support_subname": params.support_subname,
            "map_mode": params.map_mode,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_attach_support", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAttachSupportResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            support_object_name=result.get("support_object_name", params.support_object_name),
            support_subname=result.get("support_subname", params.support_subname),
            map_mode=result.get("map_mode", params.map_mode),
            attachment_support=result.get("attachment_support", []),
            map_mode_readback=result.get("map_mode_readback"),
            placement=result.get("placement"),
            fully_constrained=result.get("fully_constrained"),
            degrees_of_freedom=result.get("degrees_of_freedom"),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_add_external_geometry
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_add_external_geometry",
        title="Add external geometry to a sketch",
        description=(
            "Add external geometry to an existing Sketcher::SketchObject using "
            "FreeCAD's native addExternal(object_name, subelement_name) API.  "
            "Conservative eligibility: a standalone sketch may reference a "
            "source outside any Body; a sketch inside a PartDesign::Body may "
            "only reference a source in the same Body.  External sources from "
            "outside the sketch's Body are rejected.  The document is locked "
            "exclusively during the operation, recomputed, saved atomically, "
            "and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_add_external_geometry_tool(
        params: SketchAddExternalGeometryParams,
    ) -> SketchAddExternalGeometryResult:
        """Add external geometry to a sketch and return its info."""
        validate_direct_request("sketch_add_external_geometry", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "source_object_name": params.source_object_name,
            "source_subname": params.source_subname,
            "defining": params.defining,
            "intersection": params.intersection,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_add_external_geometry", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAddExternalGeometryResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            source_object_name=result.get("source_object_name", params.source_object_name),
            source_subname=result.get("source_subname", params.source_subname),
            defining=result.get("defining", params.defining),
            intersection=result.get("intersection", params.intersection),
            external_geometry=result.get("external_geometry", []),
            external_geo=result.get("external_geo"),
            external_types=result.get("external_types"),
            placement=result.get("placement"),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_revolution
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_revolution",
        title="Create a PartDesign Revolution from a sketch",
        description=(
            "Create a native PartDesign::Revolution that revolves an existing "
            "Sketcher::SketchObject around a principal origin axis.  A "
            "PartDesign::Body is created if the sketch is not already inside "
            "one; otherwise the existing Body is reused.  The sketch is added "
            "to the Body via body.addObject(sketch), preserving its identity, "
            "geometry, and parametric editability.  The Revolution profile is "
            "set to the sketch, and *axis* and *angle* are applied.  The "
            "document is recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_revolution_tool(params: SketchRevolutionParams) -> SketchRevolutionResult:
        """Create a PartDesign Revolution from a sketch and return its info."""
        validate_direct_request("sketch_revolution", params.model_dump())
        if math.isnan(params.angle) or math.isinf(params.angle):
            raise ValueError("angle must be a finite number.")
        if params.angle <= 0:
            raise ValueError("angle must be positive.")
        if params.angle > 360:
            raise ValueError("angle must not exceed 360 degrees.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "axis": params.axis,
            "angle": params.angle,
            "revolution_name": params.revolution_name,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_revolution", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchRevolutionResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            body_name=result.get("body_name", params.body_name),
            revolution_name=result.get("revolution_name", params.revolution_name),
            profile_name=result.get("profile_name", params.sketch_name),
            axis=result.get("axis", params.axis),
            angle=result.get("angle", params.angle),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_groove
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_groove",
        title="Create a PartDesign Groove from a sketch",
        description=(
            "Create a native PartDesign::Groove that subtracts material by "
            "revolving an existing Sketcher::SketchObject around a principal "
            "origin axis.  The sketch must already belong to an existing "
            "PartDesign::Body that contains a valid base solid (Body.Tip).  The "
            "Groove profile is set to the sketch, and *axis* and *angle* are "
            "applied.  The document is recomputed, saved atomically, and its "
            "revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_groove_tool(params: SketchGrooveParams) -> SketchGrooveResult:
        """Create a PartDesign Groove from a sketch and return its info."""
        validate_direct_request("sketch_groove", params.model_dump())
        if math.isnan(params.angle) or math.isinf(params.angle):
            raise ValueError("angle must be a finite number.")
        if params.angle <= 0:
            raise ValueError("angle must be positive.")
        if params.angle > 360:
            raise ValueError("angle must not exceed 360 degrees.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "sketch_name": params.sketch_name,
            "axis": params.axis,
            "angle": params.angle,
            "groove_name": params.groove_name,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_groove", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchGrooveResult(
            document_id=params.document_id,
            sketch_name=result.get("sketch_name", params.sketch_name),
            body_name=result.get("body_name", params.body_name),
            groove_name=result.get("groove_name", params.groove_name),
            profile_name=result.get("profile_name", params.sketch_name),
            axis=result.get("axis", params.axis),
            angle=result.get("angle", params.angle),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_additive_pipe
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_additive_pipe",
        title="Create a PartDesign AdditivePipe from a sketch and spine",
        description=(
            "Create a native PartDesign::AdditivePipe that sweeps an existing "
            "Sketcher::SketchObject profile along an existing spine wire.  The "
            "target PartDesign::Body must already exist and its Tip must be a "
            "valid solid (e.g. a Pad).  The sketch must already be a member of "
            "the specified Body; ownership is not silently changed.  The spine "
            "object must already exist, hold a non-null Shape with at least one "
            "wire/edge, and remains outside Body.Group.  *spine_subname* may "
            "scope the spine to a single edge.  The document is recomputed, "
            "saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_additive_pipe_tool(params: SketchAdditivePipeParams) -> SketchAdditivePipeResult:
        """Create a PartDesign AdditivePipe from a sketch and spine and return its info."""
        validate_direct_request("sketch_additive_pipe", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "sketch_name": params.sketch_name,
            "spine_object_name": params.spine_object_name,
            "spine_subname": params.spine_subname,
            "pipe_name": params.pipe_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_additive_pipe", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAdditivePipeResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            pipe_name=result.get("pipe_name", params.pipe_name),
            profile_name=result.get("profile_name", params.sketch_name),
            spine_object_name=result.get("spine_object_name", params.spine_object_name),
            spine_subname=result.get("spine_subname", params.spine_subname),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_subtractive_pipe
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_subtractive_pipe",
        title="Create a PartDesign SubtractivePipe from a sketch and spine",
        description=(
            "Create a native PartDesign::SubtractivePipe that sweeps an existing "
            "Sketcher::SketchObject profile along an existing spine wire, "
            "subtracting material from the Body's current Tip.  The target "
            "PartDesign::Body must already exist and its Tip must be a valid "
            "solid (e.g. a Pad).  The sketch must already be a member of the "
            "specified Body; ownership is not silently changed.  The spine "
            "object must already exist, hold a non-null Shape with at least one "
            "wire/edge, and remains outside Body.Group.  *spine_subname* may "
            "scope the spine to a single edge.  The document is recomputed, "
            "saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_subtractive_pipe_tool(params: SketchSubtractivePipeParams) -> SketchSubtractivePipeResult:
        """Create a PartDesign SubtractivePipe from a sketch and spine and return its info."""
        validate_direct_request("sketch_subtractive_pipe", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "sketch_name": params.sketch_name,
            "spine_object_name": params.spine_object_name,
            "spine_subname": params.spine_subname,
            "pipe_name": params.pipe_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_subtractive_pipe", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchSubtractivePipeResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            pipe_name=result.get("pipe_name", params.pipe_name),
            profile_name=result.get("profile_name", params.sketch_name),
            spine_object_name=result.get("spine_object_name", params.spine_object_name),
            spine_subname=result.get("spine_subname", params.spine_subname),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_helix
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_helix",
        title="Create a native PartDesign AdditiveHelix or SubtractiveHelix",
        description=(
            "Create a native PartDesign::AdditiveHelix or PartDesign::SubtractiveHelix "
            "from an existing sketch profile and a reference axis.  The profile sketch "
            "determines the radial location of the helix; the reference axis defines "
            "the screw axis.  Exactly two of pitch, height and turns must be provided; "
            "the kernel derives the third.  The document is recomputed, saved "
            "atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_helix_tool(params: SketchHelixParams) -> SketchHelixResult:
        """Create a PartDesign Helix from a sketch profile and axis and return its info."""
        validate_direct_request("sketch_helix", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "sketch_name": params.sketch_name,
            "feature_name": params.feature_name,
            "operation": params.operation,
            "reference_axis": params.reference_axis,
            "pitch": params.pitch,
            "height": params.height,
            "turns": params.turns,
            "handedness": params.handedness,
            "reversed": params.reversed,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_helix", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchHelixResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            feature_name=result.get("feature_name", params.feature_name),
            feature_type=result.get("feature_type", "PartDesign::AdditiveHelix"),
            profile_name=result.get("profile_name", params.sketch_name),
            reference_axis=result.get("reference_axis"),
            pitch=result.get("pitch"),
            height=result.get("height"),
            turns=result.get("turns"),
            handedness=result.get("handedness", params.handedness),
            reversed=result.get("reversed", params.reversed),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_additive_loft
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_additive_loft",
        title="Create a PartDesign AdditiveLoft from a sketch profile and sections",
        description=(
            "Create a native PartDesign::AdditiveLoft that lofts an existing "
            "Sketcher::SketchObject profile through existing section sketches.  "
            "The target PartDesign::Body must already exist and its Tip must be "
            "a valid solid (e.g. a Pad).  The profile sketch and all section "
            "sketches must already be members of the specified Body; ownership "
            "is not silently changed.  *ruled* and *closed* control the loft "
            "surface type and closure.  The document is recomputed, saved "
            "atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_additive_loft_tool(params: SketchAdditiveLoftParams) -> SketchAdditiveLoftResult:
        """Create a PartDesign AdditiveLoft from a sketch profile and sections and return its info."""
        validate_direct_request("sketch_additive_loft", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "sketch_name": params.sketch_name,
            "section_names": params.section_names,
            "loft_name": params.loft_name,
            "ruled": params.ruled,
            "closed": params.closed,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_additive_loft", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchAdditiveLoftResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            loft_name=result.get("loft_name", params.loft_name),
            profile_name=result.get("profile_name", params.sketch_name),
            section_names=result.get("section_names", params.section_names),
            ruled=result.get("ruled", params.ruled),
            closed=result.get("closed", params.closed),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_subtractive_loft
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_subtractive_loft",
        title="Create a PartDesign SubtractiveLoft from a sketch profile and sections",
        description=(
            "Create a native PartDesign::SubtractiveLoft that lofts an existing "
            "Sketcher::SketchObject profile through existing section sketches, "
            "subtracting material from the Body's current Tip.  The target "
            "PartDesign::Body must already exist and its Tip must be a valid "
            "solid (e.g. a Pad).  The profile sketch and all section sketches "
            "must already be members of the specified Body; ownership is not "
            "silently changed.  *ruled* and *closed* control the loft surface "
            "type and closure.  The document is recomputed, saved atomically, "
            "and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_subtractive_loft_tool(params: SketchSubtractiveLoftParams) -> SketchSubtractiveLoftResult:
        """Create a PartDesign SubtractiveLoft from a sketch profile and sections and return its info."""
        validate_direct_request("sketch_subtractive_loft", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "sketch_name": params.sketch_name,
            "section_names": params.section_names,
            "loft_name": params.loft_name,
            "ruled": params.ruled,
            "closed": params.closed,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_subtractive_loft", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchSubtractiveLoftResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            loft_name=result.get("loft_name", params.loft_name),
            profile_name=result.get("profile_name", params.sketch_name),
            section_names=result.get("section_names", params.section_names),
            ruled=result.get("ruled", params.ruled),
            closed=result.get("closed", params.closed),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # sketch_hole
    # ------------------------------------------------------------------
    @server.tool(
        name="sketch_hole",
        title="Create a native PartDesign Hole from a sketch profile and base face",
        description=(
            "Create a native PartDesign::Hole that uses an existing "
            "Sketcher::SketchObject as its Profile (LinkSub) and a base face "
            "as its Base (LinkSub), with Diameter and Depth applied as requested.  "
            "The target Body must already exist and its Tip must be a valid solid "
            "(e.g. a Pad).  The sketch must already be a member of the specified "
            "Body, must contain a circle, and must be attached to the target face "
            "via sketch_attach_support before calling this operation.  Ownership "
            "is never silently changed.  The document is recomputed, saved "
            "atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def sketch_hole_tool(params: SketchHoleParams) -> SketchHoleResult:
        """Create a PartDesign Hole from a sketch profile and base face and return its info."""
        validate_direct_request("sketch_hole", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "body_name": params.body_name,
            "sketch_name": params.sketch_name,
            "base_object_name": params.base_object_name,
            "base_subname": params.base_subname,
            "diameter": params.diameter,
            "depth": params.depth,
            "hole_name": params.hole_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "sketch_hole", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SketchHoleResult(
            document_id=params.document_id,
            body_name=result.get("body_name", params.body_name),
            hole_name=result.get("hole_name", params.hole_name),
            profile_name=result.get("profile_name", params.sketch_name),
            base_object_name=result.get("base_object_name", params.base_object_name),
            base_subname=result.get("base_subname", params.base_subname),
            diameter=result.get("diameter", params.diameter),
            depth=result.get("depth", params.depth),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # partdesign_fillet
    # ------------------------------------------------------------------
    @server.tool(
        name="partdesign_fillet",
        title="Create a PartDesign Fillet on a solid feature",
        description=(
            "Create a native PartDesign::Fillet that rounds selected edges of an "
            "existing solid feature inside a PartDesign::Body.  The target feature "
            "must already belong to a Body, or the document must contain exactly one "
            "(unambiguous) Body.  *edge_indices* are 1-based edge indices of the "
            "target feature; *radius* must be finite and positive.  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def partdesign_fillet_tool(params: PartDesignFilletParams) -> PartDesignFilletResult:
        """Create a PartDesign Fillet on a solid feature and return its info."""
        validate_direct_request("partdesign_fillet", params.model_dump())
        if math.isnan(params.radius) or math.isinf(params.radius):
            raise ValueError("radius must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "edge_indices": params.edge_indices,
            "radius": params.radius,
            "fillet_name": params.fillet_name,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "partdesign_fillet", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return PartDesignFilletResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            body_name=result.get("body_name", params.body_name),
            fillet_name=result.get("fillet_name", params.fillet_name),
            base_feature=result.get("base_feature", params.object_name),
            edge_indices=result.get("edge_indices", params.edge_indices),
            radius=result.get("radius", params.radius),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # partdesign_chamfer
    # ------------------------------------------------------------------
    @server.tool(
        name="partdesign_chamfer",
        title="Create a PartDesign Chamfer on a solid feature",
        description=(
            "Create a native PartDesign::Chamfer that chamfers selected edges of an "
            "existing solid feature inside a PartDesign::Body.  The target feature "
            "must already belong to a Body, or the document must contain exactly one "
            "(unambiguous) Body.  *edge_indices* are 1-based edge indices of the "
            "target feature; *size* must be finite and positive.  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def partdesign_chamfer_tool(params: PartDesignChamferParams) -> PartDesignChamferResult:
        """Create a PartDesign Chamfer on a solid feature and return its info."""
        validate_direct_request("partdesign_chamfer", params.model_dump())
        if math.isnan(params.size) or math.isinf(params.size):
            raise ValueError("size must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "edge_indices": params.edge_indices,
            "size": params.size,
            "chamfer_name": params.chamfer_name,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "partdesign_chamfer", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return PartDesignChamferResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            body_name=result.get("body_name", params.body_name),
            chamfer_name=result.get("chamfer_name", params.chamfer_name),
            base_feature=result.get("base_feature", params.object_name),
            edge_indices=result.get("edge_indices", params.edge_indices),
            size=result.get("size", params.size),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # partdesign_linear_pattern
    # ------------------------------------------------------------------
    @server.tool(
        name="partdesign_linear_pattern",
        title="Create a PartDesign Linear Pattern on a solid feature",
        description=(
            "Create a native PartDesign::LinearPattern that patterns an existing "
            "solid feature along a principal axis inside a PartDesign::Body.  The "
            "target feature must already belong to a Body, or the document must "
            "contain exactly one (unambiguous) Body.  *direction* selects the "
            "principal axis ('X_Axis', 'Y_Axis', or 'Z_Axis'); *length* must be "
            "finite and positive; *occurrences* must be an integer >= 2.  The "
            "document is recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def partdesign_linear_pattern_tool(params: PartDesignLinearPatternParams) -> PartDesignLinearPatternResult:
        """Create a PartDesign Linear Pattern on a solid feature and return its info."""
        validate_direct_request("partdesign_linear_pattern", params.model_dump())
        if math.isnan(params.length) or math.isinf(params.length):
            raise ValueError("length must be a finite number.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "direction": params.direction,
            "length": params.length,
            "occurrences": params.occurrences,
            "linear_pattern_name": params.linear_pattern_name,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "partdesign_linear_pattern", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return PartDesignLinearPatternResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            body_name=result.get("body_name", params.body_name),
            linear_pattern_name=result.get("linear_pattern_name", params.linear_pattern_name),
            base_feature=result.get("base_feature", params.object_name),
            direction=result.get("direction", params.direction),
            direction_edge_index=result.get("direction_edge_index", 1),
            length=result.get("length", params.length),
            occurrences=result.get("occurrences", params.occurrences),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # partdesign_polar_pattern
    # ------------------------------------------------------------------
    @server.tool(
        name="partdesign_polar_pattern",
        title="Create a PartDesign Polar Pattern on a solid feature",
        description=(
            "Create a native PartDesign::PolarPattern that patterns an existing "
            "solid feature around a principal axis inside a PartDesign::Body.  The "
            "target feature must already belong to a Body, or the document must "
            "contain exactly one (unambiguous) Body.  *axis* selects the "
            "principal axis ('X_Axis', 'Y_Axis', or 'Z_Axis'); *angle* must be "
            "finite, positive, and at most 360 degrees; *occurrences* must be an "
            "integer >= 2.  *axis_reference* optionally specifies an explicit "
            "axis as '<object_name>.<subelement>' (e.g. 'Pad.Edge1'), taking "
            "precedence over *axis* for axis resolution.  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def partdesign_polar_pattern_tool(params: PartDesignPolarPatternParams) -> PartDesignPolarPatternResult:
        """Create a PartDesign Polar Pattern on a solid feature and return its info."""
        validate_direct_request("partdesign_polar_pattern", params.model_dump())
        if math.isnan(params.angle) or math.isinf(params.angle):
            raise ValueError("angle must be a finite number.")
        if params.angle <= 0:
            raise ValueError("angle must be positive")
        if params.angle > 360:
            raise ValueError("angle must be at most 360 degrees.")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "axis": params.axis,
            "angle": params.angle,
            "occurrences": params.occurrences,
            "polar_pattern_name": params.polar_pattern_name,
            "body_name": params.body_name,
            "axis_reference": params.axis_reference or "",
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "partdesign_polar_pattern", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return PartDesignPolarPatternResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            body_name=result.get("body_name", params.body_name),
            polar_pattern_name=result.get("polar_pattern_name", params.polar_pattern_name),
            base_feature=result.get("base_feature", params.object_name),
            axis=result.get("axis", params.axis),
            axis_reference=result.get("axis_reference", params.axis_reference),
            axis_edge_index=result.get("axis_edge_index", 1),
            angle=result.get("angle", params.angle),
            occurrences=result.get("occurrences", params.occurrences),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # partdesign_mirrored
    # ------------------------------------------------------------------
    @server.tool(
        name="partdesign_mirrored",
        title="Create a PartDesign Mirrored feature on a solid feature",
        description=(
            "Create a native PartDesign::Mirrored that mirrors an existing solid "
            "feature across a principal origin plane inside a PartDesign::Body.  The "
            "target feature must already belong to a Body, or the document must "
            "contain exactly one (unambiguous) Body.  *plane* selects the principal "
            "plane ('XY_Plane', 'XZ_Plane', or 'YZ_Plane').  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def partdesign_mirrored_tool(params: PartDesignMirroredParams) -> PartDesignMirroredResult:
        """Create a PartDesign Mirrored feature on a solid feature and return its info."""
        validate_direct_request("partdesign_mirrored", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "plane": params.plane,
            "mirrored_name": params.mirrored_name,
            "body_name": params.body_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "partdesign_mirrored", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return PartDesignMirroredResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            body_name=result.get("body_name", params.body_name),
            mirrored_name=result.get("mirrored_name", params.mirrored_name),
            base_feature=result.get("base_feature", params.object_name),
            plane=result.get("plane", params.plane),
            mirror_face_index=result.get("mirror_face_index", 1),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # partdesign_thickness
    # ------------------------------------------------------------------
    @server.tool(
        name="partdesign_thickness",
        title="Create a PartDesign Thickness on a solid feature",
        description=(
            "Create a native PartDesign::Thickness that hollows an existing "
            "solid feature into a shell of uniform wall thickness inside a "
            "PartDesign::Body.  The target feature must already belong to a "
            "Body, or the document must contain exactly one (unambiguous) "
            "Body.  *thickness* must be finite and positive (millimetres); "
            "*reversed* controls the offset direction.  FreeCAD 1.1.4 exposes "
            "only the Mode='Skin' enumeration for Thickness direction and does "
            "not expose a settable property for selecting faces to remove, so "
            "face removal is not supported; the resulting solid is validated "
            "as non-null with at least one solid.  The document is "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def partdesign_thickness_tool(params: PartDesignThicknessParams) -> PartDesignThicknessResult:
        """Create a PartDesign Thickness on a solid feature and return its info."""
        validate_direct_request("partdesign_thickness", params.model_dump())
        if math.isnan(params.thickness) or math.isinf(params.thickness):
            raise ValueError("thickness must be a finite number.")
        if params.thickness <= 0:
            raise ValueError("thickness must be positive")

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "thickness": params.thickness,
            "reversed": params.reversed,
            "thickness_name": params.thickness_name,
            "body_name": params.body_name,
            "faces": params.faces,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "partdesign_thickness", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return PartDesignThicknessResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            body_name=result.get("body_name", params.body_name),
            thickness_name=result.get("thickness_name", params.thickness_name),
            base_feature=result.get("base_feature", params.object_name),
            thickness_value=result.get("thickness_value", params.thickness),
            direction=result.get("direction", "outward" if params.reversed else "inward"),
            mode=result.get("mode", "Skin"),
            base=result.get("base"),
            removed_faces=result.get("removed_faces", params.faces),
            base_volume=result.get("base_volume"),
            volume_reduction=result.get("volume_reduction"),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            solids_count=result.get("solids_count", 0),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # tank
    # ------------------------------------------------------------------
    @server.tool(
        name="tank",
        title="Create tank",
        description=(
            "Add a rectangular Part::Box (tank) to an existing document. "
            "Parameters *length*, *width*, *height* must be positive numbers "
            "(millimetres). The document is locked exclusively during the "
            "operation."
        ),
        structured_output=True,
    )
    def tank_tool(params: TankParams) -> ObjectInfo:
        """Create a tank and return its info."""
        # Manual positive check
        validate_direct_request("tank", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "length": params.length,
            "width": params.width,
            "height": params.height,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "tank", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        info = ObjectInfo(
            name=params.object_name,
            type=result.get("type", "Part::Box"),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            length=result.get("length"),
            width=result.get("width"),
            height=result.get("height"),
        )
        return info

    # ------------------------------------------------------------------
    # tubular_coil
    # ------------------------------------------------------------------
    @server.tool(
        name="tubular_coil",
        title="Create tubular coil",
        description=(
            "Add a tubular helix coil to an existing document using a "
            "Part::Helix and pipe. Parameters *coil_radius*, *tube_radius*, "
            "*num_turns*, *pitch* must be positive numbers (millimetres). "
            "The document is locked exclusively during the operation."
        ),
        structured_output=True,
    )
    def tubular_coil_tool(params: TubularCoilParams) -> ObjectInfo:
        """Create a tubular coil and return its info."""
        validate_direct_request("tubular_coil", params.model_dump())

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "coil_radius": params.coil_radius,
            "tube_radius": params.tube_radius,
            "num_turns": params.num_turns,
            "pitch": params.pitch,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "tubular_coil", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        info = ObjectInfo(
            name=params.object_name,
            type=result.get("type", "Part::Feature"),
            shape_type=result.get("shape_type"),
            volume=result.get("volume"),
            radius=result.get("radius"),
        )
        return info

    # ------------------------------------------------------------------
    # freecad_sweep_wire
    # ------------------------------------------------------------------
    @server.tool(
        name="freecad_sweep_wire",
        title="Sweep a circular profile along a Wire into one standalone solid",
        description=(
            "Sweep a circular profile along an existing standalone Wire spine "
            "or an analytical helix spine using the native FreeCAD Part pipe "
            "API and produce a single standalone ``Part::Feature`` solid named "
            "*object_name*.  No PartDesign Body or base Pad is required, and "
            "the result is not fused into any other solid.  The profile diameter "
            "is *diameter* millimetres and is positioned perpendicular to the "
            "spine tangent at the start point.  For *spine_type='helix'*, "
            "provide *helix_radius*, *helix_pitch*, and *helix_height* (mm); "
            "the helix is built in memory and optionally mirrored/translated "
            "for handedness and *helix_start_z*.  Optionally provide "
            "*inner_diameter* to sweep two concentric circular profiles and "
            "boolean-cut the inner from the outer, producing a hollow pipe.  "
            "The complete wire is swept in one continuous pass (no splitting "
            "into separate solids).  The document is locked exclusively, "
            "recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def freecad_sweep_wire_tool(params: SweepWireParams) -> SweepWireResult:
        """Sweep a circular profile along a Wire or analytical Helix and return the solid info."""
        try:
            validate_direct_request("freecad_sweep_wire", params.model_dump())
        except ValueError as exc:
            # Surface the field-specific validation message through the MCP tool
            # layer instead of a generic "Error executing tool" so callers can
            # act on the offending field.
            return CallToolResult(  # type: ignore[return-value]
                is_error=True,
                content=[TextContent(type="text", text=str(exc))],
            )

        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "spine_type": params.spine_type,
            "diameter": params.diameter,
            "object_name": params.object_name,
            "workspace": params.workspace or "",
        }
        if params.spine_type == "helix":
            bridge_params["helix_radius"] = params.helix_radius
            bridge_params["helix_pitch"] = params.helix_pitch
            bridge_params["helix_height"] = params.helix_height
            bridge_params["helix_handedness"] = params.helix_handedness
            bridge_params["helix_start_z"] = params.helix_start_z
        else:
            if params.spine_object_name is not None:
                bridge_params["spine_object_name"] = params.spine_object_name
        if params.inner_diameter is not None:
            bridge_params["inner_diameter"] = params.inner_diameter
        result = _run_bridge_op(bridge, "freecad_sweep_wire", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return SweepWireResult(
            document_id=params.document_id,
            object_name=result.get("object_name", params.object_name),
            type=result.get("type", "Part::Feature"),
            shape_type=result.get("shape_type", "Solid"),
            spine_object_name=result.get("spine_object_name"),
            diameter=result.get("diameter", params.diameter),
            radius=result.get("radius", params.diameter / 2.0),
            inner_diameter=result.get("inner_diameter"),
            wall_thickness=result.get("wall_thickness"),
            is_hollow=result.get("is_hollow", False),
            volume=result.get("volume", 0.0),
            solids_count=result.get("solids_count", 1),
            bounding_box=result.get("bounding_box"),
            meta_before=result.get("meta_before", {}),
        )

    # ------------------------------------------------------------------
    # create_snapshot
    # ------------------------------------------------------------------
    @server.tool(
        name="create_snapshot",
        title="Create revision snapshot",
        description=(
            "Create a revision snapshot of the current saved document.  The "
            "persisted ``.fcstd`` artifact and its metadata sidecar are copied "
            "to the snapshots directory inside the workspace, associated with "
            "the document's current revision number.  Snapshot creation is "
            "atomic and never compromises the current document if it fails. "
            "A retention policy keeps at most 10 snapshots per document, "
            "deleting the oldest (lowest revision) when the limit is exceeded."
        ),
        structured_output=True,
    )
    def create_snapshot_tool(params: CreateSnapshotParams) -> CreateSnapshotResult:
        """Create a revision snapshot and return snapshot info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "create_snapshot", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return CreateSnapshotResult(
            document_id=params.document_id,
            revision=result.get("revision", 0),
            snapshot_path=result.get("snapshot_path", ""),
            meta_path=result.get("meta_path", ""),
        )

    # ------------------------------------------------------------------
    # list_snapshots
    # ------------------------------------------------------------------
    @server.tool(
        name="list_snapshots",
        title="List revision snapshots",
        description=(
            "List all revision snapshots for a document with basic metadata "
            "(revision number, paths, timestamps).  Snapshots are returned "
            "sorted by revision ascending (oldest first)."
        ),
        structured_output=True,
    )
    def list_snapshots_tool(params: ListSnapshotsParams) -> ListSnapshotsResult:
        """List revision snapshots and return snapshot metadata."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "list_snapshots", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return ListSnapshotsResult(
            document_id=params.document_id,
            snapshots=result.get("snapshots", []),
            count=result.get("count", 0),
        )

    # ------------------------------------------------------------------
    # restore_snapshot
    # ------------------------------------------------------------------
    @server.tool(
        name="restore_snapshot",
        title="Restore document from snapshot",
        description=(
            "Restore a document from a selected revision snapshot.  Before "
            "replacing the current document, its state is preserved as a "
            "preservation snapshot.  After atomic replacement, the restored "
            "document is validated via reopen validation.  If validation "
            "fails, the previous artifact is restored.  Snapshots are "
            "identified by document ID and revision number."
        ),
        structured_output=True,
    )
    def restore_snapshot_tool(params: RestoreSnapshotParams) -> RestoreSnapshotResult:
        """Restore a document from a revision snapshot and return recovery info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "revision": params.revision,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "restore_snapshot", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return RestoreSnapshotResult(
            document_id=result["document_id"],
            previous_revision=result["previous_revision"],
            restored_revision=result["restored_revision"],
            snapshot_revision=result["snapshot_revision"],
            restored_from_snapshot=result["restored_from_snapshot"],
            preservation_snapshot=result.get("preservation_snapshot"),
            validation=result.get("validation"),
        )

    # ------------------------------------------------------------------
    # shape_diagnostics (M16.1)
    # ------------------------------------------------------------------
    @server.tool(
        name="shape_diagnostics",
        title="Shape diagnostics",
        description=(
            "Report shape validity and diagnostics for an existing object. "
            "Read-only: never mutates the document.  Guards against OCCError "
            "from isValid() on null shapes.  Returns is_null, is_valid, "
            "shape_type, solid/face/edge/vertex counts, and per-solid "
            "validity and topology information."
        ),
        structured_output=True,
    )
    def shape_diagnostics_tool(params: ShapeDiagnosticsParams) -> ShapeDiagnosticsResult:
        """Diagnose a shape and return validity and topology info."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "shape_diagnostics", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return ShapeDiagnosticsResult(
            document_id=params.document_id,
            object_name=params.object_name,
            type=result.get("type", ""),
            has_shape=result.get("has_shape", False),
            is_null=result.get("is_null"),
            is_valid=result.get("is_valid"),
            shape_type=result.get("shape_type"),
            solid_count=result.get("solid_count", 0),
            face_count=result.get("face_count", 0),
            edge_count=result.get("edge_count", 0),
            vertex_count=result.get("vertex_count", 0),
            per_solid=result.get("per_solid", []),
        )

    # ------------------------------------------------------------------
    # topology_inspection (M16.2)
    # ------------------------------------------------------------------
    @server.tool(
        name="topology_inspection",
        title="Topology inspection",
        description=(
            "Inspect topology of an existing object's shape.  Read-only.  "
            "Reports Faces/Edges/Vertexes/Solids counts and supports controlled "
            "indexed or named subelement inspection (e.g. subelement_index=0 "
            "or subelement_name='Face1').  Never silently accepts out-of-range "
            "references."
        ),
        structured_output=True,
    )
    def topology_inspection_tool(params: TopologyInspectionParams) -> TopologyInspectionResult:
        """Inspect topology and optionally resolve a subelement."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "workspace": params.workspace or "",
        }
        if params.subelement_index is not None:
            bridge_params["subelement_index"] = params.subelement_index
        if params.subelement_name is not None:
            bridge_params["subelement_name"] = params.subelement_name
        bridge_params["sample_count"] = params.sample_count
        if params.sample_edge_index is not None:
            bridge_params["sample_edge_index"] = params.sample_edge_index
        if params.section_origin is not None:
            bridge_params["section_origin"] = params.section_origin
        if params.section_normal is not None:
            bridge_params["section_normal"] = params.section_normal
        if params.section_reference is not None:
            bridge_params["section_reference"] = params.section_reference
        bridge_params["section_sample_count"] = params.section_sample_count
        bridge_params["section_half_plane"] = params.section_half_plane
        result = _run_bridge_op(bridge, "topology_inspection", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return TopologyInspectionResult(
            document_id=params.document_id,
            object_name=params.object_name,
            type=result.get("type", ""),
            has_shape=result.get("has_shape", False),
            solid_count=result.get("solid_count", 0),
            face_count=result.get("face_count", 0),
            edge_count=result.get("edge_count", 0),
            vertex_count=result.get("vertex_count", 0),
            subelement=result.get("subelement"),
            subelement_error=result.get("subelement_error"),
            wire_length=result.get("wire_length"),
            edges=result.get("edges"),
            samples=result.get("samples"),
            sampling=result.get("sampling"),
            section=result.get("section"),
        )

    # ------------------------------------------------------------------
    # reference_validation (M16.3)
    # ------------------------------------------------------------------
    @server.tool(
        name="reference_validation",
        title="Reference validation",
        description=(
            "Validate whether a requested subelement reference currently "
            "exists on an object's shape.  Read-only.  Returns existence, "
            "kind, index, name, and metadata.  Explicitly documents that "
            "FaceN/EdgeN names are positional and can change meaning after "
            "topology modifications.  Does not claim persistent identity."
        ),
        structured_output=True,
    )
    def reference_validation_tool(params: ReferenceValidationParams) -> ReferenceValidationResult:
        """Validate a subelement reference on a shape."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "subelement_reference": params.subelement_reference,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "reference_validation", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return ReferenceValidationResult(
            document_id=params.document_id,
            object_name=params.object_name,
            type=result.get("type", ""),
            has_shape=result.get("has_shape", False),
            reference=params.subelement_reference,
            exists=result.get("exists", False),
            kind=result.get("kind"),
            index=result.get("index"),
            name=result.get("name"),
            metadata=result.get("metadata", {}),
            warning=result.get(
                "warning",
                "FaceN/EdgeN names are positional and can change meaning after topology modifications.",
            ),
        )

    # ------------------------------------------------------------------
    # remove_splitter (M16.4)
    # ------------------------------------------------------------------
    @server.tool(
        name="remove_splitter",
        title="Remove splitter",
        description=(
            "Explicit user-invoked removeSplitter() on an existing object's "
            "shape.  Returns a new shape via a result object; does not "
            "silently replace or mutate the original document object.  Reports "
            "before/after validity and topology counts.  The document is "
            "locked, recomputed, saved atomically, and its revision is bumped."
        ),
        structured_output=True,
    )
    def remove_splitter_tool(params: RemoveSplitterParams) -> RemoveSplitterResult:
        """Remove splitter from a shape and return a new result object."""
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "result_name": params.result_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "remove_splitter", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return RemoveSplitterResult(
            document_id=params.document_id,
            object_name=params.object_name,
            result_name=result.get("result_name", params.result_name),
            type=result.get("type", "Part::Feature"),
            before=result.get("before", {}),
            after=result.get("after", {}),
            volume=result.get("volume"),
            bounding_box=result.get("bounding_box"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # assembly_create (M17)
    # ------------------------------------------------------------------
    @server.tool(
        name="assembly_create",
        title="Create assembly",
        description=(
            "Create a native FreeCAD 1.1.4 Assembly::AssemblyObject with "
            "Type='Assembly' (required for the native solver) and an "
            "Assembly::JointGroup child named *joint_group_name* (default "
            "'Joints').  Components are added afterwards with "
            "assembly_add_component and joints with assembly_create_joint / "
            "assembly_ground_component.  The document is locked exclusively "
            "during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def assembly_create_tool(params: AssemblyCreateParams) -> AssemblyCreateResult:
        """Create an assembly and return its info."""
        validate_direct_request("assembly_create", params.model_dump())
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "assembly_name": params.assembly_name,
            "joint_group_name": params.joint_group_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "assembly_create", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return AssemblyCreateResult(
            document_id=params.document_id,
            assembly_name=result.get("assembly_name", params.assembly_name),
            joint_group_name=result.get("joint_group_name", params.joint_group_name),
            type=result.get("type", "Assembly::AssemblyObject"),
            solver_type=result.get("solver_type", "Assembly"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # assembly_add_component (M17)
    # ------------------------------------------------------------------
    @server.tool(
        name="assembly_add_component",
        title="Add component to assembly",
        description=(
            "Link an existing document object into an assembly as an App::Link "
            "component with an explicit placement (x, y, z in millimetres).  The "
            "original (linked) object is never modified; its volume before and "
            "after recompute is reported as evidence.  Requires an assembly "
            "created by assembly_create.  The document is locked exclusively "
            "during the operation and saved atomically."
        ),
        structured_output=True,
    )
    def assembly_add_component_tool(params: AssemblyAddComponentParams) -> AssemblyAddComponentResult:
        """Add a component link to an assembly and return its info."""
        validate_direct_request("assembly_add_component", params.model_dump())
        for name, value in (("x", params.x), ("y", params.y), ("z", params.z)):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{name} must be a finite number.")
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "assembly_name": params.assembly_name,
            "object_name": params.object_name,
            "component_name": params.component_name,
            "x": params.x,
            "y": params.y,
            "z": params.z,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "assembly_add_component", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return AssemblyAddComponentResult(
            document_id=params.document_id,
            assembly_name=result.get("assembly_name", params.assembly_name),
            component_name=result.get("component_name", params.component_name),
            object_name=result.get("object_name", params.object_name),
            type=result.get("type", "App::Link"),
            placement=result.get("placement"),
            target_volume_before=result.get("target_volume_before"),
            target_volume_after=result.get("target_volume_after"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # assembly_create_joint (M17)
    # ------------------------------------------------------------------
    @server.tool(
        name="assembly_create_joint",
        title="Create assembly joint",
        description=(
            "Create a native Fixed or Revolute joint between two assembly "
            "components.  Connectors are assigned with the verified "
            "JointObject.setJointConnectors API using subelement references on "
            "the components' geometry (e.g. ['Face6', 'Vertex7']); refs must "
            "exist on the original objects or the operation fails with a "
            "structured error.  NOTE: setJointConnectors may reposition "
            "components through its preSolve step - both components' placements "
            "before and after are reported.  Detach1/Detach2 only protect "
            "placements during recompute, not connector setup, so they are not "
            "exposed.  The document is locked exclusively during the operation "
            "and saved atomically."
        ),
        structured_output=True,
    )
    def assembly_create_joint_tool(params: AssemblyCreateJointParams) -> AssemblyCreateJointResult:
        """Create a joint between two assembly components."""
        validate_direct_request("assembly_create_joint", params.model_dump())
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "assembly_name": params.assembly_name,
            "joint_name": params.joint_name,
            "joint_type": params.joint_type,
            "component1": params.component1,
            "refs1": params.refs1,
            "component2": params.component2,
            "refs2": params.refs2,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "assembly_create_joint", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return AssemblyCreateJointResult(
            document_id=params.document_id,
            assembly_name=result.get("assembly_name", params.assembly_name),
            joint_name=result.get("joint_name", params.joint_name),
            joint_type=result.get("joint_type", params.joint_type),
            joint_type_actual=result.get("joint_type_actual", ""),
            component1=result.get("component1", params.component1),
            refs1=result.get("refs1", params.refs1),
            component2=result.get("component2", params.component2),
            refs2=result.get("refs2", params.refs2),
            component1_placement_before=result.get("component1_placement_before"),
            component2_placement_before=result.get("component2_placement_before"),
            component1_placement_after=result.get("component1_placement_after"),
            component2_placement_after=result.get("component2_placement_after"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # assembly_ground_component (M17)
    # ------------------------------------------------------------------
    @server.tool(
        name="assembly_ground_component",
        title="Ground assembly component",
        description=(
            "Ground an assembly component with a native GroundedJoint "
            "(JointObject.GroundedJoint).  A grounded component is fixed in "
            "place during solve; the GroundedJoint is a distinct proxy type "
            "(ObjectToGround property) and is never modeled as a regular Joint. "
            "The document is locked exclusively during the operation and saved "
            "atomically."
        ),
        structured_output=True,
    )
    def assembly_ground_component_tool(params: AssemblyGroundComponentParams) -> AssemblyGroundComponentResult:
        """Ground an assembly component."""
        validate_direct_request("assembly_ground_component", params.model_dump())
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "assembly_name": params.assembly_name,
            "component_name": params.component_name,
            "ground_name": params.ground_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "assembly_ground_component", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return AssemblyGroundComponentResult(
            document_id=params.document_id,
            assembly_name=result.get("assembly_name", params.assembly_name),
            ground_name=result.get("ground_name", params.ground_name),
            component_name=result.get("component_name", params.component_name),
            type=result.get("type", "App::FeaturePython"),
            meta_before=result.get("meta_before"),
        )

    # ------------------------------------------------------------------
    # assembly_solve (M17)
    # ------------------------------------------------------------------
    @server.tool(
        name="assembly_solve",
        title="Solve assembly",
        description=(
            "Run the native assembly solver (assembly.solve()).  Returns the "
            "native solve status (0 = success), per-component placements and "
            "connectivity, plus the assembly's joints and grounded joints.  "
            "Read-only with respect to the saved artifact: the document is "
            "recomputed after solving but not saved."
        ),
        structured_output=True,
    )
    def assembly_solve_tool(params: AssemblySolveParams) -> AssemblySolveResult:
        """Solve the assembly and return structured results."""
        validate_direct_request("assembly_solve", params.model_dump())
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "assembly_name": params.assembly_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "assembly_solve", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return AssemblySolveResult(
            document_id=params.document_id,
            assembly_name=result.get("assembly_name", params.assembly_name),
            solve_status=result.get("solve_status", -1),
            solved=result.get("solved", False),
            components=result.get("components", []),
            joints=result.get("joints", []),
            grounded_joints=result.get("grounded_joints", []),
        )

    # ------------------------------------------------------------------
    # assembly_inspect (M17)
    # ------------------------------------------------------------------
    @server.tool(
        name="assembly_inspect",
        title="Inspect assembly",
        description=(
            "Inspect a native assembly's hierarchy (read-only).  Reports "
            "components (App::Link and direct children) with placements, "
            "connectivity and volumes; regular joints (JointType, Reference1/"
            "Reference2 with subelement names); and grounded joints "
            "(ObjectToGround).  Read-only; does not modify or save the "
            "document."
        ),
        structured_output=True,
    )
    def assembly_inspect_tool(params: AssemblyInspectParams) -> AssemblyInspectResult:
        """Inspect an assembly and return structured hierarchy info."""
        validate_direct_request("assembly_inspect", params.model_dump())
        bridge = _make_bridge(settings)
        bridge_params: dict[str, Any] = {
            "document_id": params.document_id,
            "assembly_name": params.assembly_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "assembly_inspect", bridge_params)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]

        return AssemblyInspectResult(
            document_id=params.document_id,
            assembly_name=result.get("assembly_name", params.assembly_name),
            type=result.get("type", "Assembly::AssemblyObject"),
            solver_type=result.get("solver_type", ""),
            joint_group_name=result.get("joint_group_name"),
            component_count=result.get("component_count", 0),
            joint_count=result.get("joint_count", 0),
            grounded_joint_count=result.get("grounded_joint_count", 0),
            components=result.get("components", []),
            joints=result.get("joints", []),
            grounded_joints=result.get("grounded_joints", []),
        )

    # custom_property_add
    @server.tool(
        name="custom_property_add",
        description="Add a custom property to an existing object.",
        structured_output=True,
    )
    def custom_property_add_tool(params: CustomPropertyAddParams) -> CustomPropertyAddResult:
        validate_direct_request("custom_property_add", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "property_name": params.property_name,
            "property_type": params.property_type,
            "value": params.value,
            "group": params.group,
            "documentation": params.documentation,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "custom_property_add", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return CustomPropertyAddResult(
            object_name=result.get("object_name", params.object_name),
            property_name=result.get("property_name", params.property_name),
            property_type=result.get("property_type", params.property_type),
            value=result.get("value"),
            revision=result.get("revision"),
        )

    # custom_property_get
    @server.tool(
        name="custom_property_get",
        description="Inspect custom property definitions and values.",
        structured_output=True,
    )
    def custom_property_get_tool(params: CustomPropertyGetParams) -> CustomPropertyGetResult:
        validate_direct_request("custom_property_get", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "property_name": params.property_name,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "custom_property_get", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return CustomPropertyGetResult(
            object_name=result.get("object_name", params.object_name),
            property_name=params.property_name or None,
            property_type=result.get("property_type"),
            value=result.get("value"),
            properties=result.get("properties"),
        )

    # custom_property_set
    @server.tool(
        name="custom_property_set",
        description="Update an existing custom property value.",
        structured_output=True,
    )
    def custom_property_set_tool(params: CustomPropertySetParams) -> CustomPropertySetResult:
        validate_direct_request("custom_property_set", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "property_name": params.property_name,
            "value": params.value,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "custom_property_set", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return CustomPropertySetResult(
            object_name=result.get("object_name", params.object_name),
            property_name=result.get("property_name", params.property_name),
            value=result.get("value"),
            revision=result.get("revision"),
        )


    # spreadsheet_create
    @server.tool(name="spreadsheet_create", description="Create a Spreadsheet::Sheet.", structured_output=True)
    def spreadsheet_create_tool(params: SpreadsheetCreateParams) -> SpreadsheetCreateResult:
        validate_direct_request("spreadsheet_create", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "spreadsheet_create", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return SpreadsheetCreateResult(object_name=result.get("object_name", params.object_name), revision=result.get("revision"))

    # spreadsheet_get_cell
    @server.tool(name="spreadsheet_get_cell", description="Read a spreadsheet cell.", structured_output=True)
    def spreadsheet_get_cell_tool(params: SpreadsheetGetCellParams) -> SpreadsheetGetCellResult:
        validate_direct_request("spreadsheet_get_cell", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "cell": params.cell, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "spreadsheet_get_cell", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return SpreadsheetGetCellResult(object_name=result.get("object_name", params.object_name), cell=result.get("cell", params.cell), value=result.get("value"))

    # spreadsheet_set_cell
    @server.tool(name="spreadsheet_set_cell", description="Write a spreadsheet cell.", structured_output=True)
    def spreadsheet_set_cell_tool(params: SpreadsheetSetCellParams) -> SpreadsheetSetCellResult:
        validate_direct_request("spreadsheet_set_cell", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "cell": params.cell, "value": params.value, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "spreadsheet_set_cell", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return SpreadsheetSetCellResult(object_name=result.get("object_name", params.object_name), cell=result.get("cell", params.cell), value=result.get("value"), revision=result.get("revision"))


    # expression_set
    @server.tool(name="expression_set", description="Set or remove an expression on a property.", structured_output=True)
    def expression_set_tool(params: ExpressionSetParams) -> ExpressionSetResult:
        validate_direct_request("expression_set", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "property_name": params.property_name, "expression": params.expression, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "expression_set", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ExpressionSetResult(object_name=result.get("object_name", params.object_name), property_name=result.get("property_name", params.property_name), expression=result.get("expression"), value=result.get("value"), revision=result.get("revision"))

    # expression_inspect
    @server.tool(name="expression_inspect", description="Inspect expressions on an object.", structured_output=True)
    def expression_inspect_tool(params: ExpressionInspectParams) -> ExpressionInspectResult:
        validate_direct_request("expression_inspect", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "expression_inspect", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ExpressionInspectResult(object_name=result.get("object_name", params.object_name), expressions=result.get("expressions", []))


    # component_library_register
    @server.tool(name="component_library_register", description="Register a component template.", structured_output=True)
    def component_library_register_tool(params: ComponentLibraryRegisterParams) -> ComponentLibraryRegisterResult:
        validate_direct_request("component_library_register", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "template_id": params.template_id, "template_name": params.template_name or params.object_name, "material_metadata": params.material_metadata, "interface_contracts": params.interface_contracts, "standard_id": params.standard_id, "part_number": params.part_number, "units": params.units, "license": params.license, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "component_library_register", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ComponentLibraryRegisterResult(template_id=result.get("template_id", params.template_id), template_name=result.get("template_name"), source_document_id=result.get("source_document_id"), source_object_name=result.get("source_object_name"), schema_version=result.get("schema_version"), registered_at=result.get("registered_at"), material_metadata=result.get("material_metadata"), interface_contracts=result.get("interface_contracts"), standard_id=result.get("standard_id"), part_number=result.get("part_number"), units=result.get("units"), license=result.get("license"))

    # component_library_list
    @server.tool(name="component_library_list", description="List registered component templates.", structured_output=True)
    def component_library_list_tool(params: ComponentLibraryListParams) -> ComponentLibraryListResult:
        validate_direct_request("component_library_list", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "component_library_list", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ComponentLibraryListResult(entries=result.get("entries", []))

    # component_library_lookup
    @server.tool(name="component_library_lookup", description="Look up a registered component template.", structured_output=True)
    def component_library_lookup_tool(params: ComponentLibraryLookupParams) -> ComponentLibraryLookupResult:
        validate_direct_request("component_library_lookup", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"template_id": params.template_id, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "component_library_lookup", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ComponentLibraryLookupResult(template_id=result.get("template_id", params.template_id), template_name=result.get("template_name"), source_document_id=result.get("source_document_id"), source_object_name=result.get("source_object_name"), schema_version=result.get("schema_version"), registered_at=result.get("registered_at"), material_metadata=result.get("material_metadata"), interface_contracts=result.get("interface_contracts"), standard_id=result.get("standard_id"), part_number=result.get("part_number"), units=result.get("units"), license=result.get("license"))

    # design_table_create
    @server.tool(name="design_table_create", description="Create a design table for a template.", structured_output=True)
    def design_table_create_tool(params: DesignTableCreateParams) -> DesignTableCreateResult:
        validate_direct_request("design_table_create", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"template_id": params.template_id, "table_id": params.table_id, "configurations": params.configurations, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "design_table_create", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return DesignTableCreateResult(table_id=result.get("table_id", params.table_id), template_id=result.get("template_id", params.template_id), configurations=result.get("configurations", []))

    # design_table_inspect
    @server.tool(name="design_table_inspect", description="Inspect a design table.", structured_output=True)
    def design_table_inspect_tool(params: DesignTableInspectParams) -> DesignTableInspectResult:
        validate_direct_request("design_table_inspect", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"table_id": params.table_id, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "design_table_inspect", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return DesignTableInspectResult(table_id=result.get("table_id", params.table_id), template_id=result.get("template_id"), configurations=result.get("configurations", []))

    # design_table_lookup
    @server.tool(name="design_table_lookup", description="Look up a design table configuration.", structured_output=True)
    def design_table_lookup_tool(params: DesignTableLookupParams) -> DesignTableLookupResult:
        validate_direct_request("design_table_lookup", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"table_id": params.table_id, "config_name": params.config_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "design_table_lookup", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return DesignTableLookupResult(table_id=r.get("table_id", params.table_id), template_id=r.get("template_id"), configuration=r.get("configuration"))

    # design_table_apply
    @server.tool(name="design_table_apply", description="Apply a design table configuration to an instance.", structured_output=True)
    def design_table_apply_tool(params: DesignTableApplyParams) -> DesignTableApplyResult:
        validate_direct_request("design_table_apply", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "table_id": params.table_id, "config_name": params.config_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "design_table_apply", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return DesignTableApplyResult(object_name=r.get("object_name", params.object_name), table_id=r.get("table_id", params.table_id), config_name=r.get("config_name", params.config_name), updated=r.get("updated", {}), revision=r.get("revision"), recomputed=r.get("recomputed"))

    # component_configure
    @server.tool(name="component_configure", description="Configure a component instance.", structured_output=True)
    def component_configure_tool(params: ComponentConfigureParams) -> ComponentConfigureResult:
        validate_direct_request("component_configure", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_name": params.object_name, "updates": params.updates, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "component_configure", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ComponentConfigureResult(object_name=result.get("object_name", params.object_name), updated=result.get("updated", {}), revision=result.get("revision"), recomputed=result.get("recomputed"))

    # manufacturing_export_step
    @server.tool(name="manufacturing_export_step", description="Export STEP with provenance manifest.", structured_output=True)
    def manufacturing_export_step_tool(params: ManufacturingExportStepParams) -> ManufacturingExportStepResult:
        validate_direct_request("manufacturing_export_step", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_names": params.object_names, "step_path": params.step_path, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "manufacturing_export_step", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return ManufacturingExportStepResult(document_id=r.get("document_id", params.document_id), step_path=r.get("step_path", params.step_path or ""), exported_count=r.get("exported_count", 0), file_size_bytes=r.get("file_size_bytes", 0), format=r.get("format", "step"), manifest_path=r.get("manifest_path", ""), success=r.get("success", False))

    # manufacturing_export_stl
    @server.tool(name="manufacturing_export_stl", description="Export STL with provenance manifest.", structured_output=True)
    def manufacturing_export_stl_tool(params: ManufacturingExportStlParams) -> ManufacturingExportStlResult:
        validate_direct_request("manufacturing_export_stl", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "object_names": params.object_names, "stl_path": params.stl_path or "", "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "manufacturing_export_stl", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        mesh = r.get("mesh") or {}
        return ManufacturingExportStlResult(
            document_id=r.get("document_id", params.document_id),
            stl_path=r.get("stl_path", params.stl_path or ""),
            exported_count=r.get("exported_count", 0),
            file_size_bytes=r.get("file_size_bytes", 0),
            format=r.get("format", "stl"),
            manifest_path=r.get("manifest_path", ""),
            success=r.get("success", False),
            mesh_point_count=mesh.get("point_count"),
            mesh_face_count=mesh.get("face_count"),
            mesh_valid=mesh.get("valid"),
            bounding_box_match=r.get("bounding_box_match"),
        )

    # fem_prepare
    @server.tool(name="fem_prepare", description="Prepare a referenced face for FEM analysis: validate planarity and straight boundary, write BREP and record artifacts.", structured_output=True)
    def fem_prepare_tool(params: FemPrepareParams) -> FemPrepareResult:
        validate_direct_request("fem_prepare", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "fixed_face": params.fixed_face,
            "load_face": params.load_face,
            "young_modulus": params.young_modulus,
            "poisson_ratio": params.poisson_ratio,
            "load_direction": params.load_direction,
            "load_magnitude": params.load_magnitude,
            "mesh_size": params.mesh_size,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "fem_prepare", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        face = r.get("face") or {}
        return FemPrepareResult(
            document_id=r.get("document_id", params.document_id),
            fem_dir=r.get("fem_dir", ""),
            brep_path=r.get("brep_path", ""),
            record_path=r.get("record_path", ""),
            generation=r.get("generation", 0),
            status=r.get("status", ""),
            usable=r.get("usable", False),
            success=r.get("success", False),
            face_area=face.get("area"),
            face_center=face.get("center"),
            face_normal=face.get("normal"),
            face_surface=face.get("surface"),
            face_wire_count=face.get("wire_count"),
            face_edge_count=face.get("edge_count"),
            bounding_box=r.get("bounding_box"),
        )

    # fem_mesh
    @server.tool(name="fem_mesh", description="Generate a 3D volume mesh from a prepared FEM analysis using Gmsh.", structured_output=True)
    def fem_mesh_tool(params: FemMeshParams) -> FemMeshResult:
        validate_direct_request("fem_mesh", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        if params.mesh_size is not None:
            bp["mesh_size"] = params.mesh_size
        result = _run_bridge_op(bridge, "fem_mesh", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return FemMeshResult(
            document_id=r.get("document_id", params.document_id),
            fem_dir=r.get("fem_dir", ""),
            mesh_path=r.get("mesh_path", ""),
            record_path=r.get("record_path", ""),
            generation=r.get("generation", 0),
            status=r.get("status", ""),
            usable=r.get("usable", False),
            success=r.get("success", False),
            mesh_generation=r.get("mesh_generation"),
            solve_generation=r.get("solve_generation"),
            node_count=r.get("node_count"),
            element_count=r.get("element_count"),
            c3d10_count=r.get("c3d10_count"),
            mesh_size=r.get("mesh_size"),
            element_type=r.get("element_type"),
            gmsh_version=r.get("gmsh_version"),
        )

    # fem_solve
    @server.tool(name="fem_solve", description="Solve a prepared, meshed FEM analysis with CalculiX (C3D10 static). Uses only the current analysis record and mesh artifact.", structured_output=True)
    def fem_solve_tool(params: FemSolveParams) -> FemSolveResult:
        validate_direct_request("fem_solve", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "fem_solve", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return FemSolveResult(
            document_id=r.get("document_id", params.document_id),
            fem_dir=r.get("fem_dir", ""),
            deck_path=r.get("deck_path", ""),
            record_path=r.get("record_path", ""),
            generation=r.get("generation", 0),
            status=r.get("status", ""),
            usable=r.get("usable", False),
            success=r.get("success", False),
            solve_generation=r.get("solve_generation"),
            mesh_generation=r.get("mesh_generation"),
            fixed_node_count=r.get("fixed_node_count"),
            load_node_count=r.get("load_node_count"),
            solver_version=r.get("solver_version"),
            solver_return_code=r.get("solver_return_code"),
            max_abs_displacement=r.get("max_abs_displacement"),
            max_abs_stress=r.get("max_abs_stress"),
            provenance=r.get("provenance"),
        )

    # fem_inspect
    @server.tool(name="fem_inspect", description="Read-only inspection of the current FEM analysis lifecycle, mesh, solve state, and recorded provenance.", structured_output=True)
    def fem_inspect_tool(params: FemInspectParams) -> FemInspectResult:
        validate_direct_request("fem_inspect", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "fem_inspect", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return FemInspectResult(
            document_id=r.get("document_id", params.document_id),
            object_name=r.get("object_name"),
            fem_dir=r.get("fem_dir", ""),
            record_path=r.get("record_path", ""),
            meta_path=r.get("meta_path", ""),
            meta_exists=r.get("meta_exists", False),
            generation=r.get("generation", 0),
            status=r.get("status", ""),
            usable=r.get("usable", False),
            analysis_state=r.get("analysis_state"),
            mesh_generation=r.get("mesh_generation"),
            solve_generation=r.get("solve_generation"),
            mesh_current=r.get("mesh_current", False),
            solve_current=r.get("solve_current", False),
            engineering_reviewed=r.get("engineering_reviewed", False),
            latest_attempt=r.get("latest_attempt"),
            last_successful_prepare=r.get("last_successful_prepare"),
            last_successful_mesh=r.get("last_successful_mesh"),
            last_successful_solve=r.get("last_successful_solve"),
            artifacts=r.get("artifacts"),
            success=r.get("success", False),
        )

    # piping_calculate
    @server.tool(name="piping_calculate", description="Stateless piping hydraulics and internal convective heat-transfer calculation. Uses Darcy friction factor (not Fanning); Colebrook-White for turbulent flow; Dittus-Boelter within documented applicability. No FreeCAD dependency.", structured_output=True)
    def piping_calculate_tool(params: PipingCalculateParams) -> PipingCalculateResult:
        validate_direct_request("piping_calculate", params.model_dump())
        bridge = _make_bridge(settings)
        bp = params.model_dump()
        result = _run_bridge_op(bridge, "piping_calculate", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return PipingCalculateResult(**result)

    # thermal_prepare
    @server.tool(name="thermal_prepare", description="Prepare a referenced solid for thermal analysis: validate cold/hot planar faces, export generation-specific BREP, write canonical thermal record.", structured_output=True)
    def thermal_prepare_tool(params: ThermalPrepareParams) -> ThermalPrepareResult:
        validate_direct_request("thermal_prepare", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "object_name": params.object_name,
            "cold_face": params.cold_face,
            "cold_temperature": params.cold_temperature,
            "hot_face": params.hot_face,
            "hot_temperature": params.hot_temperature,
            "conductivity": params.conductivity,
            "mesh_size": params.mesh_size,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "thermal_prepare", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return ThermalPrepareResult(
            document_id=r.get("document_id", params.document_id),
            fem_dir=r.get("fem_dir", ""),
            brep_path=r.get("brep_path", ""),
            record_path=r.get("record_path", ""),
            generation=r.get("generation", 0),
            status=r.get("status", ""),
            usable=r.get("usable", False),
            cold_face=r.get("cold_face"),
            hot_face=r.get("hot_face"),
            success=r.get("success", False),
        )


    # thermal_solve
    @server.tool(name="thermal_solve", description="Solve a prepared, meshed thermal analysis with CalculiX (DC3D10 steady-state). Computes boundary heat rates via SPR using nodal NTEMP.", structured_output=True)
    def thermal_solve_tool(params: ThermalSolveParams) -> ThermalSolveResult:
        validate_direct_request("thermal_solve", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {
            "document_id": params.document_id,
            "workspace": params.workspace or "",
        }
        result = _run_bridge_op(bridge, "thermal_solve", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return ThermalSolveResult(
            document_id=r.get("document_id", params.document_id),
            fem_dir=r.get("fem_dir", ""),
            deck_path=r.get("deck_path", ""),
            record_path=r.get("record_path", ""),
            generation=r.get("generation", 0),
            status=r.get("status", ""),
            usable=r.get("usable", False),
            success=r.get("success", False),
            solve_generation=r.get("solve_generation"),
            mesh_generation=r.get("mesh_generation"),
            solver_version=r.get("solver_version"),
            solver_return_code=r.get("solver_return_code"),
            cold_heat_rate=r.get("cold_heat_rate", 0.0),
            cold_heat_rate_magnitude=r.get("cold_heat_rate_magnitude", 0.0),
            hot_heat_rate=r.get("hot_heat_rate", 0.0),
            hot_heat_rate_magnitude=r.get("hot_heat_rate_magnitude", 0.0),
            energy_imbalance=r.get("energy_imbalance", 0.0),
            provenance=r.get("provenance"),
        )


    # ------------------------------------------------------------------
    # cancel_operation
    # ------------------------------------------------------------------
    @server.tool(
        name="cancel_operation",
        title="Cancel operation",
        description=(
            "Cancel a running solver operation (fem_mesh, fem_solve, thermal_solve) "
            "by its request_id. Terminates the FreeCAD child process and its entire "
            "process tree using Windows Job Objects. Returns cancellation status."
        ),
        structured_output=True,
    )
    def cancel_operation_tool(params: CancelOperationParams) -> CancelOperationResult:
        """Cancel a running solver operation."""
        from freecad_mcp.freecad_bridge.bridge import FreeCadBridge

        result = FreeCadBridge.cancel_operation(params.request_id)
        return CancelOperationResult(
            ok=result.get("ok", False),
            cancelled=result.get("cancelled", False),
            request_id=result.get("request_id", params.request_id),
            pid=result.get("pid"),
            error=result.get("error"),
            error_code=result.get("error_code"),
        )


    # manufacturing_import_stl
    @server.tool(name="manufacturing_import_stl", description="Import STL into a document as a mesh with provenance manifest.", structured_output=True)
    def manufacturing_import_stl_tool(params: ManufacturingImportStlParams) -> ManufacturingImportStlResult:
        validate_direct_request("manufacturing_import_stl", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "stl_path": params.stl_path, "import_name": params.import_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "manufacturing_import_stl", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return ManufacturingImportStlResult(
            document_id=r.get("document_id", params.document_id),
            imported_count=r.get("imported_count", 0),
            imported_object_names=r.get("imported_object_names", []),
            imported_object_types=r.get("imported_object_types", []),
            mesh_point_count=r.get("mesh_point_count", 0),
            mesh_face_count=r.get("mesh_face_count", 0),
            mesh_valid=r.get("mesh_valid", False),
            bounding_box=r.get("bounding_box"),
            volume=r.get("volume"),
            volume_reliable=r.get("volume_reliable", False),
            file_size_bytes=r.get("file_size_bytes", 0),
            manifest_path=r.get("manifest_path", ""),
            revision=r.get("revision"),
        )

    # manufacturing_import_step
    @server.tool(name="manufacturing_import_step", description="Import STEP into a document.", structured_output=True)
    def manufacturing_import_step_tool(params: ManufacturingImportStepParams) -> ManufacturingImportStepResult:
        validate_direct_request("manufacturing_import_step", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id": params.document_id, "step_path": params.step_path, "import_name": params.import_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "manufacturing_import_step", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return ManufacturingImportStepResult(document_id=r.get("document_id", params.document_id), imported_count=r.get("imported_count", 0), imported_object_names=r.get("imported_object_names", []), solid_count=r.get("solid_count", 0), file_size_bytes=r.get("file_size_bytes", 0), manifest_path=r.get("manifest_path", ""), revision=r.get("revision"))

    # component_interface_validate
    @server.tool(name="component_interface_validate", description="Validate compatibility of two component interfaces.", structured_output=True)
    def component_interface_validate_tool(params: ComponentInterfaceValidateParams) -> ComponentInterfaceValidateResult:
        validate_direct_request("component_interface_validate", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"document_id_1": params.document_id_1, "object_name_1": params.object_name_1, "interface_name_1": params.interface_name_1, "document_id_2": params.document_id_2, "object_name_2": params.object_name_2, "interface_name_2": params.interface_name_2, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "component_interface_validate", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return ComponentInterfaceValidateResult(compatible=r.get("compatible", False), mismatches=r.get("mismatches", []), interface_1=r.get("interface_1"), interface_2=r.get("interface_2"))

    # standard_part_lookup
    @server.tool(name="standard_part_lookup", description="Lookup standard-part entries by standard ID and optional part number.", structured_output=True)
    def standard_part_lookup_tool(params: StandardPartLookupParams) -> StandardPartLookupResult:
        validate_direct_request("standard_part_lookup", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"standard_id": params.standard_id, "part_number": params.part_number, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "standard_part_lookup", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return StandardPartLookupResult(matches=r.get("matches", []), count=r.get("count", 0))

    # standard_part_instantiate
    @server.tool(name="standard_part_instantiate", description="Instantiate a standard-part catalog entry.", structured_output=True)
    def standard_part_instantiate_tool(params: StandardPartInstantiateParams) -> StandardPartInstantiateResult:
        validate_direct_request("standard_part_instantiate", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"standard_id": params.standard_id, "part_number": params.part_number, "target_document_id": params.target_document_id, "instance_name": params.instance_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "standard_part_instantiate", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        r = result.get("result", result)
        return StandardPartInstantiateResult(instance_name=r.get("instance_name"), standard_id=r.get("standard_id"), part_number=r.get("part_number"), revision=r.get("revision"))

    # component_instantiate
    @server.tool(name="component_instantiate", description="Instantiate a registered component template.", structured_output=True)
    def component_instantiate_tool(params: ComponentInstantiateParams) -> ComponentInstantiateResult:
        validate_direct_request("component_instantiate", params.model_dump())
        bridge = _make_bridge(settings)
        bp = {"template_id": params.template_id, "target_document_id": params.target_document_id, "instance_name": params.instance_name, "workspace": params.workspace or ""}
        result = _run_bridge_op(bridge, "component_instantiate", bp)
        if isinstance(result, CallToolResult):
            return result  # type: ignore[return-value]
        return ComponentInstantiateResult(instance_name=result.get("instance_name", ""), template_id=result.get("template_id", params.template_id), revision=result.get("revision"))


class ComponentInstantiateParams(BaseModel):
    template_id: str = Field(description="Template id to instantiate.")
    target_document_id: str = Field(description="Target document id.")
    instance_name: Optional[str] = Field(default=None, description="Optional instance name.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ComponentInstantiateResult(BaseModel):
    instance_name: str
    template_id: str
    revision: Optional[int] = None


class ComponentConfigureParams(BaseModel):
    document_id: str = Field(description="Document containing the component.")
    object_name: str = Field(description="Component object name.")
    updates: List[dict] = Field(description="List of {property, value} updates.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ComponentInterfaceValidateParams(BaseModel):
    document_id_1: str = Field(description="Document containing component 1.")
    object_name_1: str = Field(description="Component object name 1.")
    interface_name_1: str = Field(description="Interface name 1.")
    document_id_2: str = Field(description="Document containing component 2.")
    object_name_2: str = Field(description="Component object name 2.")
    interface_name_2: str = Field(description="Interface name 2.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ComponentInterfaceValidateResult(BaseModel):
    compatible: bool
    mismatches: List[dict] = Field(default_factory=list)
    interface_1: Optional[dict] = None
    interface_2: Optional[dict] = None


class ManufacturingImportStepParams(BaseModel):
    document_id: str = Field(description="Target document.")
    step_path: str = Field(description="Source STEP path.")
    import_name: Optional[str] = Field(default=None, description="Optional imported object name.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ManufacturingImportStepResult(BaseModel):
    document_id: str
    imported_count: int
    imported_object_names: List[str] = Field(default_factory=list)
    solid_count: int
    file_size_bytes: int
    manifest_path: str
    revision: Optional[int] = None


class ManufacturingExportStepParams(BaseModel):
    document_id: str = Field(description="Document to export.")
    object_names: Optional[List[str]] = Field(default=None, description="Optional object names.")
    step_path: Optional[str] = Field(default=None, description="Optional output path.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ManufacturingExportStepResult(BaseModel):
    document_id: str
    step_path: str
    exported_count: int
    file_size_bytes: int
    format: str
    manifest_path: str
    success: bool


class ManufacturingExportStlParams(BaseModel):
    document_id: str = Field(description="Document to export.")
    object_names: List[str] = Field(description="Objects to export.")
    stl_path: Optional[str] = Field(default=None, description="Optional output STL path.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ManufacturingExportStlResult(BaseModel):
    document_id: str
    stl_path: str
    exported_count: int
    file_size_bytes: int
    format: str
    manifest_path: str
    success: bool
    mesh_point_count: Optional[int] = Field(default=None, description="Number of mesh points in the exported STL.")
    mesh_face_count: Optional[int] = Field(default=None, description="Number of mesh faces in the exported STL.")
    mesh_valid: Optional[bool] = Field(default=None, description="Whether the exported mesh is valid.")
    bounding_box_match: Optional[bool] = Field(default=None, description="Whether the mesh bounding box matches the source within tessellation tolerance.")


class FemPrepareParams(BaseModel):
    document_id: str = Field(description="Document containing the target object.")
    object_name: str = Field(description="Object carrying the faces to prepare.")
    fixed_face: str = Field(description="Face subelement name constrained as fixed support (e.g. 'Face1').")
    load_face: str = Field(description="Face subelement name where the load is applied (e.g. 'Face2').")
    young_modulus: float = Field(description="Young's modulus in MPa (N/mm^2).")
    poisson_ratio: float = Field(description="Poisson's ratio (unitless).")
    load_direction: str = Field(description="Load direction (e.g. 'X', 'Y', 'Z' or a vector description).")
    load_magnitude: float = Field(description="Load magnitude in N.")
    mesh_size: float = Field(description="Target mesh size in mm.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace.")


class FemPrepareResult(BaseModel):
    document_id: str
    fem_dir: str
    brep_path: str
    record_path: str
    generation: int
    status: str
    usable: bool
    success: bool
    face_area: Optional[float] = Field(default=None, description="Face area in mm^2.")
    face_center: Optional[dict[str, float]] = Field(default=None, description="Face center of mass {x, y, z} in mm.")
    face_normal: Optional[dict[str, float]] = Field(default=None, description="Face normal {x, y, z} from the plane axis.")
    face_surface: Optional[str] = Field(default=None, description="Face surface type id (e.g. 'Part::GeomPlane').")
    face_wire_count: Optional[int] = Field(default=None, description="Number of wires in the face boundary.")
    face_edge_count: Optional[int] = Field(default=None, description="Total number of edges across all boundary wires.")
    bounding_box: Optional[dict[str, float]] = Field(default=None, description="Source shape bounding box.")


class FemMeshParams(BaseModel):
    document_id: str = Field(description="Document containing the prepared FEM analysis.")
    mesh_size: Optional[float] = Field(default=None, description="Optional mesh size override in mm. Defaults to the value stored by fem_prepare.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace.")


class FemMeshResult(BaseModel):
    document_id: str
    fem_dir: str
    mesh_path: str
    record_path: str
    generation: int
    status: str
    usable: bool
    success: bool
    mesh_generation: Optional[int] = Field(default=None, description="Generation at which the mesh was produced.")
    solve_generation: Optional[int] = Field(default=None, description="Generation at which the solve was produced (cleared on remesh).")
    node_count: Optional[int] = Field(default=None, description="Number of mesh nodes.")
    element_count: Optional[int] = Field(default=None, description="Total number of mesh elements.")
    c3d10_count: Optional[int] = Field(default=None, description="Number of C3D10 second-order tetrahedra.")
    mesh_size: Optional[float] = Field(default=None, description="Target mesh size in mm.")
    element_type: Optional[str] = Field(default=None, description="Element type id (e.g. 'C3D10').")
    gmsh_version: Optional[str] = Field(default=None, description="Gmsh version string, if available.")


class FemSolveParams(BaseModel):
    document_id: str = Field(description="Document containing the prepared, meshed FEM analysis.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace.")


class FemSolveResult(BaseModel):
    document_id: str
    fem_dir: str
    deck_path: str
    record_path: str
    generation: int
    status: str
    usable: bool
    success: bool
    solve_generation: Optional[int] = Field(default=None, description="Generation at which the solve was produced.")
    mesh_generation: Optional[int] = Field(default=None, description="Generation of the mesh used by this solve.")
    fixed_node_count: Optional[int] = Field(default=None, description="Number of nodes on the fixed face.")
    load_node_count: Optional[int] = Field(default=None, description="Number of nodes on the load face.")
    solver_version: Optional[str] = Field(default=None, description="CalculiX version string, if available.")
    solver_return_code: Optional[int] = Field(default=None, description="CalculiX process return code.")
    max_abs_displacement: Optional[float] = Field(default=None, description="Maximum absolute displacement magnitude in mm.")
    max_abs_stress: Optional[float] = Field(default=None, description="Maximum absolute von Mises stress in MPa.")
    provenance: Optional[dict[str, Any]] = Field(default=None, description="Complete solve provenance record.")


class FemInspectParams(BaseModel):
    document_id: str = Field(description="Document containing the FEM analysis to inspect.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace.")


class FemInspectResult(BaseModel):
    document_id: str
    object_name: Optional[str] = Field(default=None, description="Object carrying the FEM analysis.")
    fem_dir: str
    record_path: str
    meta_path: str
    meta_exists: bool
    generation: int
    status: str
    usable: bool
    analysis_state: Optional[dict[str, Any]] = Field(default=None, description="Canonical analysis_state block.")
    mesh_generation: Optional[int] = Field(default=None, description="Generation at which the mesh was produced.")
    solve_generation: Optional[int] = Field(default=None, description="Generation at which the solve was produced.")
    mesh_current: bool = Field(default=False, description="True only when the recorded mesh generation matches the current generation and the mesh artifact exists with a matching checksum.")
    solve_current: bool = Field(default=False, description="True only when the solve and mesh generations match the current generation, the solve references the current mesh artifact/checksum, and the required solve artifacts exist with matching checksums.")
    engineering_reviewed: bool = Field(default=False, description="True only when explicitly recorded by an authorized external process; never inferred from a numerical solve.")
    latest_attempt: Optional[dict[str, Any]] = Field(default=None, description="Most recent attempt record.")
    last_successful_prepare: Optional[dict[str, Any]] = Field(default=None, description="Last successful prepare provenance.")
    last_successful_mesh: Optional[dict[str, Any]] = Field(default=None, description="Last successful mesh provenance.")
    last_successful_solve: Optional[dict[str, Any]] = Field(default=None, description="Last successful solve provenance.")
    artifacts: Optional[dict[str, Any]] = Field(default=None, description="Per-artifact path/exists/checksum state.")
    success: bool


class ManufacturingImportStlParams(BaseModel):
    document_id: str = Field(description="Target document.")
    stl_path: str = Field(description="Source STL path.")
    import_name: Optional[str] = Field(default=None, description="Optional imported object name.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ManufacturingImportStlResult(BaseModel):
    document_id: str
    imported_count: int
    imported_object_names: List[str] = Field(default_factory=list)
    imported_object_types: List[str] = Field(default_factory=list)
    mesh_point_count: int
    mesh_face_count: int
    mesh_valid: bool
    bounding_box: Optional[dict[str, Any]] = None
    volume: Optional[float] = Field(default=None, description="Mesh volume when the mesh is closed and volume is reliable.")
    volume_reliable: bool = Field(default=False, description="Whether the reported volume is reliable (closed mesh).")
    file_size_bytes: int
    manifest_path: str
    revision: Optional[int] = None


class StandardPartLookupParams(BaseModel):
    standard_id: str = Field(description="Standard identifier to search.")
    part_number: Optional[str] = Field(default=None, description="Optional part number.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class StandardPartInstantiateParams(BaseModel):
    standard_id: str = Field(description="Standard identifier.")
    part_number: str = Field(description="Part number.")
    target_document_id: str = Field(description="Target document.")
    instance_name: Optional[str] = Field(default=None, description="Optional instance name.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class StandardPartInstantiateResult(BaseModel):
    instance_name: str
    standard_id: Optional[str] = None
    part_number: Optional[str] = None
    revision: Optional[int] = None


class StandardPartLookupResult(BaseModel):
    matches: List[dict] = Field(default_factory=list)
    count: int = 0


class ComponentConfigureResult(BaseModel):
    object_name: str
    updated: dict = Field(default_factory=dict)
    revision: Optional[int] = None
    recomputed: Optional[bool] = None



class DesignTableCreateParams(BaseModel):
    template_id: str = Field(description="Template id.")
    table_id: str = Field(description="Table id.")
    configurations: List[dict] = Field(default_factory=list, description="List of {name, properties} configs.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class DesignTableCreateResult(BaseModel):
    table_id: str
    template_id: str
    configurations: List[dict] = Field(default_factory=list)


class DesignTableInspectParams(BaseModel):
    table_id: str = Field(description="Table id.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class DesignTableInspectResult(BaseModel):
    table_id: str
    template_id: Optional[str] = None
    configurations: List[dict] = Field(default_factory=list)


class DesignTableLookupParams(BaseModel):
    table_id: str = Field(description="Table id.")
    config_name: str = Field(description="Configuration name.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class DesignTableLookupResult(BaseModel):
    table_id: str
    template_id: Optional[str] = None
    configuration: Optional[dict] = None



class DesignTableApplyParams(BaseModel):
    document_id: str = Field(description="Document containing the instance.")
    object_name: str = Field(description="Instance object name.")
    table_id: str = Field(description="Design table id.")
    config_name: str = Field(description="Configuration name.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class DesignTableApplyResult(BaseModel):
    object_name: str
    table_id: str
    config_name: str
    updated: dict = Field(default_factory=dict)
    revision: Optional[int] = None
    recomputed: Optional[bool] = None



# ---------------------------------------------------------------------------
# Public registration
# ---------------------------------------------------------------------------

def register_all(server: MCPServer, settings: Settings) -> None:
    """Register every modelling tool on *server*.

    This mirrors the pattern from the outer ``tools/__init__.py``.
    """
    _register_tools(server, settings)


class PipingCalculateParams(BaseModel):
    pipe_length: float = Field(description="Pipe length (m).")
    internal_diameter: float = Field(description="Internal diameter (m).")
    absolute_roughness: float = Field(description="Absolute roughness (m).")
    fluid_density: float = Field(description="Fluid density (kg/m3).")
    dynamic_viscosity: float = Field(description="Dynamic viscosity (Pa*s).")
    volumetric_flow_rate: float = Field(description="Volumetric flow rate (m3/s).")
    fluid_thermal_conductivity: Optional[float] = Field(default=None, description="Fluid thermal conductivity (W/m/K) for heat transfer.")
    specific_heat_capacity: Optional[float] = Field(default=None, description="Specific heat capacity (J/kg/K) for heat transfer.")
    inlet_temperature: Optional[float] = Field(default=None, description="Inlet temperature (K) for heat transfer.")
    wall_temperature: Optional[float] = Field(default=None, description="Wall temperature (K) for heat transfer.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class PipingCalculateResult(BaseModel):
    ok: bool
    result: Optional[dict[str, Any]] = None
    error_code: Optional[str] = None
    error: Optional[str] = None


class ThermalPrepareParams(BaseModel):
    document_id: str = Field(description="Document id.")
    object_name: str = Field(description="Object name.")
    cold_face: str = Field(description="Cold face subelement name.")
    cold_temperature: float = Field(description="Cold face temperature (K), positive finite.")
    hot_face: str = Field(description="Hot face subelement name.")
    hot_temperature: float = Field(description="Hot face temperature (K), positive finite.")
    conductivity: float = Field(description="Thermal conductivity (W/m/K), positive finite.")
    mesh_size: float = Field(description="Mesh size (m), positive finite.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class ThermalPrepareResult(BaseModel):
    document_id: str
    fem_dir: str
    brep_path: str
    record_path: str
    generation: int
    status: str
    usable: bool
    cold_face: Optional[dict[str, Any]] = None
    hot_face: Optional[dict[str, Any]] = None
    success: bool


class ThermalSolveParams(BaseModel):
    document_id: str = Field(description="Document containing the prepared, meshed thermal analysis.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path. Defaults to FREECAD_MCP_WORKSPACE env or cwd/freecad-mcp-workspace.")


class ThermalSolveResult(BaseModel):
    document_id: str
    fem_dir: str
    deck_path: str
    record_path: str
    generation: int
    status: str
    usable: bool
    success: bool
    solve_generation: Optional[int] = Field(default=None, description="Generation at which the solve was produced.")
    mesh_generation: Optional[int] = Field(default=None, description="Generation of the mesh used by this solve.")
    solver_version: Optional[str] = Field(default=None, description="CalculiX version string, if available.")
    solver_return_code: Optional[int] = Field(default=None, description="CalculiX process return code.")
    cold_heat_rate: float = Field(description="Cold boundary heat rate (W).")
    cold_heat_rate_magnitude: float = Field(description="Cold boundary heat rate magnitude (W).")
    hot_heat_rate: float = Field(description="Hot boundary heat rate (W).")
    hot_heat_rate_magnitude: float = Field(description="Hot boundary heat rate magnitude (W).")
    energy_imbalance: float = Field(description="Energy imbalance ratio (|q_cold + q_hot| / max(|q_cold|, |q_hot|)).")
    provenance: Optional[dict[str, Any]] = Field(default=None, description="Complete solve provenance record.")


class CancelOperationParams(BaseModel):
    """Parameters for canceling a running solver operation."""
    request_id: str = Field(description="Request ID of the operation to cancel.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path.")


class CancelOperationResult(BaseModel):
    """Result of canceling a running operation."""
    ok: bool = Field(description="Whether the cancellation was successful.")
    cancelled: bool = Field(description="Whether the process tree was actually terminated.")
    request_id: str = Field(description="The request ID that was cancelled.")
    pid: Optional[int] = Field(default=None, description="Process ID that was terminated.")
    error: Optional[str] = Field(default=None, description="Error message if cancellation failed.")
    error_code: Optional[str] = Field(default=None, description="Error code if cancellation failed.")
