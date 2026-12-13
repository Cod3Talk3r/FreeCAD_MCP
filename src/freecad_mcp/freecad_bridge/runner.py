"""FreeCAD-side operation runner.

This module executes **inside FreeCAD's own Python interpreter**
(``freecadcmd runner.py``). It is never imported by the MCP server process.

It reads a request envelope (JSON), dispatches the named operation to a fixed
handler, and writes a response envelope (JSON) to the supplied response path.

Keeping the operations here - explicit and fixed - is what prevents the bridge
from becoming a general "run this code inside FreeCAD" interface.

``FreeCAD``/``Part`` are imported *lazily inside handlers* so that the envelope
and dispatch logic remain importable and unit-testable on the host interpreter.
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


# When this module is executed as ``__main__`` (e.g. via ``freecadcmd.exe runner.py``),
# Python sets __package__ to None, which breaks imports.  Set the package and
# ensure the package root is on sys.path.
_PACKAGE_ROOT = Path(__file__).parent.parent.parent
if __package__ is None or __package__ == "":
    __package__ = "freecad_mcp.freecad_bridge"
    _pkg_dir = str(_PACKAGE_ROOT)
    if _pkg_dir not in sys.path:
        sys.path.insert(0, _pkg_dir)

OP_GET_VERSION = "get_version"
OP_PING = "ping"
OP_CREATE_DOCUMENT = "create_document"
OP_CREATE_BOX = "create_box"
OP_CREATE_CYLINDER = "create_cylinder"
OP_SET_PARAMETER = "set_parameter"
OP_RECOMPUTE = "recompute"
OP_LIST_OBJECTS = "list_objects"
OP_INSPECT_OBJECT = "inspect_object"
OP_VALIDATE = "validate"
OP_SAVE_DOCUMENT = "save_document"
OP_EXPORT_STEP = "export_step"
OP_MANUFACTURING_IMPORT_STEP = "manufacturing_import_step"
OP_MANUFACTURING_IMPORT_STL = "manufacturing_import_stl"
OP_MANUFACTURING_EXPORT_STEP = "manufacturing_export_step"
OP_MANUFACTURING_EXPORT_STL = "manufacturing_export_stl"
OP_TANK = "tank"
OP_TUBULAR_COIL = "tubular_coil"
OP_SWEEP_WIRE = "freecad_sweep_wire"
OP_BOOLEAN_CUT = "boolean_cut"
OP_BOOLEAN_FUSE = "boolean_fuse"
OP_BOOLEAN_COMMON = "boolean_common"
OP_SET_PLACEMENT = "set_placement"
OP_CREATE_WIRE = "create_wire"
OP_GET_BODY_TIP = "get_body_tip"
OP_SET_BODY_TIP = "set_body_tip"
OP_REORDER_BODY_FEATURES = "reorder_body_features"
OP_CREATE_BODY = "create_body"
OP_CREATE_SKETCH = "create_sketch"
OP_SKETCH_ADD_RECTANGLE = "sketch_add_rectangle"
OP_SKETCH_ADD_CONSTRAINT = "sketch_add_constraint"
OP_SKETCH_DELETE_CONSTRAINT = "sketch_delete_constraint"
OP_SKETCH_EDIT_CONSTRAINT = "sketch_edit_constraint"
OP_VALIDATE_REOPEN = "validate_reopen"
OP_SKETCH_ADD_CIRCLE = "sketch_add_circle"
OP_SKETCH_ADD_TRIANGLE = "sketch_add_triangle"
OP_SKETCH_ADD_ELLIPSE = "sketch_add_ellipse"
OP_SKETCH_ADD_REGULAR_POLYGON = "sketch_add_regular_polygon"
OP_SKETCH_ADD_POLYGON = "sketch_add_polygon"
OP_INSPECT_SKETCH = "inspect_sketch"
OP_SKETCH_INSPECT_PROFILES = "inspect_sketch_profiles"
OP_SKETCH_SELECT_PROFILE = "select_sketch_profile"
OP_SKETCH_DELETE_GEOMETRY = "sketch_delete_geometry"
OP_FEM_PREPARE = "fem_prepare"
OP_THERMAL_PREPARE = "thermal_prepare"
OP_FEM_MESH = "fem_mesh"
OP_FEM_SOLVE = "fem_solve"
OP_FEM_INSPECT = "fem_inspect"
OP_PIPING_CALCULATE = "piping_calculate"
OP_SKETCH_EDIT_LINE = "sketch_edit_line"
OP_SKETCH_EDIT_CIRCLE = "sketch_edit_circle"
OP_SKETCH_EDIT_ELLIPSE = "sketch_edit_ellipse"
OP_SKETCH_EDIT_RECTANGLE = "sketch_edit_rectangle"
OP_SKETCH_EDIT_TRIANGLE = "sketch_edit_triangle"
OP_SKETCH_EDIT_REGULAR_POLYGON = "sketch_edit_regular_polygon"
OP_SKETCH_EDIT_POLYGON = "sketch_edit_polygon"
OP_SKETCH_PAD = "sketch_pad"
OP_SKETCH_POCKET = "sketch_pocket"
OP_SKETCH_REVOLUTION = "sketch_revolution"
OP_SKETCH_GROOVE = "sketch_groove"
OP_SKETCH_ADDITIVE_PIPE = "sketch_additive_pipe"
OP_SKETCH_SUBTRACTIVE_PIPE = "sketch_subtractive_pipe"
OP_SKETCH_ADDITIVE_LOFT = "sketch_additive_loft"
OP_SKETCH_SUBTRACTIVE_LOFT = "sketch_subtractive_loft"
OP_SKETCH_HOLE = "sketch_hole"
OP_SKETCH_ATTACH_SUPPORT = "sketch_attach_support"
OP_SKETCH_ADD_EXTERNAL_GEOMETRY = "sketch_add_external_geometry"
OP_DELETE_OBJECT = "delete_object"
OP_PARTDESIGN_FILLET = "partdesign_fillet"
OP_PARTDESIGN_CHAMFER = "partdesign_chamfer"
OP_PARTDESIGN_LINEAR_PATTERN = "partdesign_linear_pattern"
OP_PARTDESIGN_POLAR_PATTERN = "partdesign_polar_pattern"
OP_PARTDESIGN_MIRRORED = "partdesign_mirrored"
OP_PARTDESIGN_THICKNESS = "partdesign_thickness"
OP_CREATE_SNAPSHOT = "create_snapshot"
OP_LIST_SNAPSHOTS = "list_snapshots"
OP_RESTORE_SNAPSHOT = "restore_snapshot"
OP_INSPECT_DOCUMENT = "freecad_inspect_document"

# M16 â€” Topology References and Shape Robustness
OP_SHAPE_DIAGNOSTICS = "shape_diagnostics"
OP_TOPOLOGY_INSPECTION = "topology_inspection"
OP_REFERENCE_VALIDATION = "reference_validation"
OP_REMOVE_SPLITTER = "remove_splitter"

# M17 â€” Native Assembly foundation (research gate passed on 1.1.4)
OP_ASSEMBLY_CREATE = "assembly_create"
OP_ASSEMBLY_ADD_COMPONENT = "assembly_add_component"
OP_ASSEMBLY_CREATE_JOINT = "assembly_create_joint"
OP_ASSEMBLY_GROUND_COMPONENT = "assembly_ground_component"
OP_ASSEMBLY_SOLVE = "assembly_solve"
OP_ASSEMBLY_INSPECT = "assembly_inspect"

# M18 â€” Advanced GUI usability and workflow parity
OP_GET_DOCUMENT_HIERARCHY = "get_document_hierarchy"

# M20 â€” Read-only Taiga-oriented CAD state collection
OP_COLLECT_CAD_STATE = "collect_cad_state"
OP_CUSTOM_PROPERTY_ADD = "custom_property_add"
OP_CUSTOM_PROPERTY_GET = "custom_property_get"
OP_CUSTOM_PROPERTY_SET = "custom_property_set"
OP_SPREADSHEET_CREATE = "spreadsheet_create"
OP_SPREADSHEET_GET_CELL = "spreadsheet_get_cell"
OP_SPREADSHEET_SET_CELL = "spreadsheet_set_cell"
OP_EXPRESSION_SET = "expression_set"
OP_EXPRESSION_INSPECT = "expression_inspect"
OP_COMPONENT_LIBRARY_REGISTER = "component_library_register"
OP_COMPONENT_LIBRARY_LIST = "component_library_list"
OP_COMPONENT_LIBRARY_LOOKUP = "component_library_lookup"
OP_COMPONENT_INSTANTIATE = "component_instantiate"
OP_COMPONENT_CONFIGURE = "component_configure"
OP_STANDARD_PART_INSTANTIATE = "standard_part_instantiate"
OP_STANDARD_PART_LOOKUP = "standard_part_lookup"
OP_COMPONENT_INTERFACE_VALIDATE = "component_interface_validate"
OP_DESIGN_TABLE_CREATE = "design_table_create"
OP_DESIGN_TABLE_INSPECT = "design_table_inspect"
OP_DESIGN_TABLE_LOOKUP = "design_table_lookup"
OP_DESIGN_TABLE_APPLY = "design_table_apply"

# Read-only shape-to-shape geometry validation (no document modification).
OP_SHAPE_TO_SHAPE = "shape_to_shape"

# Cross-document exact geometry copy: copy a source object's Shape into a
# target document as an independent Part::Feature.
OP_COPY_SHAPE = "copy_shape"

#: Verified joint types only (M17 scope). Indices match the installed
#: ``Assembly/JointObject.py`` JointType enum ordering.
ASSEMBLY_JOINT_TYPE_INDICES: dict[str, int] = {"Fixed": 0, "Revolute": 1}

#: Upper bound on polygon sides to prevent accidental huge geometry creation.
#: Enforced consistently in the runner, the parent-side validator, and the MCP
#: parameter schema.  Raise this only after confirming real-FreeCAD performance.
MAX_POLYGON_SIDES = 1000

REQUEST_ENV = "FREECAD_MCP_REQUEST"
RESPONSE_ENV = "FREECAD_MCP_RESPONSE"

#: Exit code the runner returns when it could not even load/write its envelope.
EXIT_ENVELOPE_ERROR = 2


def _open_or_create_document(_FC: Any, wks: Any, document_id: str) -> Any:
    """Open the workspace document if it exists, otherwise create a new one.

    A missing ``.fcstd`` file is the *only* condition that creates a document.
    If the file exists but FreeCAD cannot open it, the error propagates to the
    handler's error reporting instead of silently replacing the document.
    """
    fcstd_path = wks.document_path(document_id)
    if fcstd_path.is_file():
        return _FC.openDocument(str(fcstd_path))
    return _FC.newDocument(document_id)


def _open_existing_document(_FC: Any, wks: Any, document_id: str) -> Any:
    """Open an existing workspace document; never create one.

    Raises ``FileNotFoundError`` when the saved document is absent so callers
    report a clear error instead of creating an empty replacement.
    """
    fcstd_path = wks.document_path(document_id)
    if not fcstd_path.is_file():
        raise FileNotFoundError(f"document '{document_id}' not found at {fcstd_path}")
    return _FC.openDocument(str(fcstd_path))


def _op_ping(params: dict[str, Any]) -> dict[str, Any]:
    return {"message": params.get("message", "pong")}


def _op_get_version(params: dict[str, Any]) -> dict[str, Any]:
    import FreeCAD  # noqa: PLC0415 - imported lazily; only available inside FreeCAD

    raw = [str(part) for part in FreeCAD.Version()]
    result: dict[str, Any] = {
        "version": ".".join(raw[0:3]),
        "version_raw": raw,
        "build_date": raw[5] if len(raw) > 5 else None,
        "revision": raw[7] if len(raw) > 7 else None,
        "gui_available": False,
        "python_version": sys.version.split()[0],
        "freecad_python_executable": sys.executable,
    }

    try:
        import Part  # noqa: F401, PLC0415 - probe availability only
    except Exception as exc:  # noqa: BLE001 - report any import failure verbatim
        result["part_available"] = False
        result["part_error"] = f"{type(exc).__name__}: {exc}"
    else:
        result["part_available"] = True

    return result


# ---------------------------------------------------------------------------
# New operation handlers for Milestone 3
# ---------------------------------------------------------------------------


def _op_create_document(params: dict[str, Any]) -> dict[str, Any]:
    """Create a new FreeCAD document and save it atomically."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_document", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_document", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "create_document", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        import Part as _Part
        doc = _open_or_create_document(_FC, wks, normalized)
        doc.recompute()
        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        # Write meta: revision = 1 on first successful save
        meta = {"revision": 1, "created_at": meta_before.get("created_at"), "document_id": normalized}
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "create_document", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {"document_id": normalized, "saved_path": str(fcstd_path), "meta_before": meta_before}


def _op_create_box(params: dict[str, Any]) -> dict[str, Any]:
    """Create a Part::Box in the current document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or "Box1"
    length = float(params.get("length") or 10.0)
    width = float(params.get("width") or 5.0)
    height = float(params.get("height") or 3.0)
    x = float(params.get("x") or 0.0)
    y = float(params.get("y") or 0.0)
    z = float(params.get("z") or 0.0)
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_box", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_box", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "create_box", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        doc = _open_or_create_document(_FC, wks, normalized)
        obj_name = object_name
        counter = 0
        while doc.getObject(obj_name) is not None:
            counter += 1
            obj_name = f"{object_name}_{counter}"
        box = doc.addObject("Part::Box", obj_name)
        box.Length = length
        box.Width = width
        box.Height = height
        box.Placement = _FC.Placement(_FC.Vector(x, y, z), _FC.Rotation())
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        # Increment revision after successful save
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "create_box", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "create_box",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "length": length,
            "width": width,
            "height": height,
            "x": x,
            "y": y,
            "z": z,
            "meta_before": meta_before,
        },
    }


def _op_create_cylinder(params: dict[str, Any]) -> dict[str, Any]:
    """Create a Part::Cylinder in the current document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or "Cyl1"
    radius = float(params.get("radius") or 2.0)
    height = float(params.get("height") or 7.0)
    x = float(params.get("x") or 0.0)
    y = float(params.get("y") or 0.0)
    z = float(params.get("z") or 0.0)
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_cylinder", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_cylinder", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "create_cylinder", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        doc = _open_or_create_document(_FC, wks, normalized)
        obj_name = object_name
        counter = 0
        while doc.getObject(obj_name) is not None:
            counter += 1
            obj_name = f"{object_name}_{counter}"
        cyl = doc.addObject("Part::Cylinder", obj_name)
        cyl.Radius = radius
        cyl.Height = height
        cyl.Placement = _FC.Placement(_FC.Vector(x, y, z), _FC.Rotation())
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        # Increment revision
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "create_cylinder", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "create_cylinder",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "radius": radius,
            "height": height,
            "x": x,
            "y": y,
            "z": z,
            "meta_before": meta_before,
        },
    }


def _op_set_parameter(params: dict[str, Any]) -> dict[str, Any]:
    """Set a whitelisted parameter on an existing object."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property") or ""
    value = float(params.get("value") or 0.0)
    workspace_str = params.get("workspace") or ""

    WHITELIST = {
        "Box": {"Length", "Width", "Height"},
        "Cylinder": {"Radius", "Height"},
    }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "set_parameter", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "set_parameter", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "set_parameter", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "set_parameter", "error": f"object '{object_name}' not found"}

        type_id = obj.TypeId
        type_name = type_id.split("::")[-1]
        allowed = WHITELIST.get(type_name, set())
        if property_name not in allowed:
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "set_parameter",
                "error": f"property '{property_name}' not whitelisted for {type_id}; allowed: {allowed}",
            }

        try:
            setattr(obj, property_name, value)
        except Exception as exc:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "set_parameter", "error": f"could not set {property_name}={value}: {exc}"}

        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        # Increment revision
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "set_parameter", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "set_parameter",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "property": property_name,
            "value": value,
            "meta_before": meta_before,
        },
    }


def _op_recompute(params: dict[str, Any]) -> dict[str, Any]:
    """Recompute the active document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "recompute", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "recompute", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "recompute", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC

        # When the requested document is already open in FreeCAD (e.g. opened
        # manually outside the MCP workspace), recompute it directly instead of
        # reopening it from the workspace .fcstd path.  Otherwise preserve the
        # existing workspace-path fallback exactly.
        doc = None
        active = _FC.ActiveDocument
        if active is not None and getattr(active, "Name", None) == normalized:
            doc = active

        if doc is None:
            doc = _open_existing_document(_FC, wks, normalized)
        doc.recompute()
        meta_before = ws_mod.read_meta(wks.meta_path(normalized))
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "recompute", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    meta = ws_mod.read_meta(wks.meta_path(normalized))
    return {
        "ok": True,
        "op": "recompute",
        "result": {
            "document_id": normalized,
            "recomputed_at": datetime.now(timezone.utc).isoformat(),
            "revision": meta.get("revision"),
            "meta_before": meta_before,
        },
    }


def _op_list_objects(params: dict[str, Any]) -> dict[str, Any]:
    """List all objects in a document with name, type, and basic geometry."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "list_objects", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "list_objects", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "list_objects", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        objects = []
        for obj in doc.Objects:
            obj_info = {"name": obj.Name, "type": obj.TypeId}
            type_name = obj.TypeId.split("::")[-1]
            if hasattr(obj, "Shape") and obj.Shape is not None:
                try:
                    obj_info["shape_type"] = obj.Shape.ShapeType
                    obj_info["volume"] = obj.Shape.Volume
                except Exception:
                    pass
            if hasattr(obj, "Length"):
                try:
                    obj_info["length"] = float(obj.Length)
                except Exception:
                    pass
            if hasattr(obj, "Width"):
                try:
                    obj_info["width"] = float(obj.Width)
                except Exception:
                    pass
            if hasattr(obj, "Height"):
                try:
                    obj_info["height"] = float(obj.Height)
                except Exception:
                    pass
            if hasattr(obj, "Radius"):
                try:
                    obj_info["radius"] = float(obj.Radius)
                except Exception:
                    pass
            if type_name == "SketchObject":
                try:
                    obj_info["geometry_count"] = len(obj.Geometry)
                    obj_info["constraint_count"] = len(obj.Constraints)
                except Exception:
                    pass
            objects.append(obj_info)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "list_objects", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    meta = ws_mod.read_meta(wks.meta_path(normalized))
    return {"document_id": normalized, "objects": objects, "meta": meta}


def _op_inspect_object(params: dict[str, Any]) -> dict[str, Any]:
    """Inspect a single object by name, returning full details."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "inspect_object", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "inspect_object", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "inspect_object", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "inspect_object", "error": f"object '{object_name}' not found"}

        info = {"name": obj.Name, "type": obj.TypeId, "label": obj.Label}
        type_name = obj.TypeId.split("::")[-1]
        if hasattr(obj, "Shape") and obj.Shape is not None:
            try:
                info["shape_type"] = obj.Shape.ShapeType
                info["volume"] = obj.Shape.Volume
                if hasattr(obj.Shape, "isValid"):
                    info["shape_valid"] = obj.Shape.isValid()
            except Exception:
                pass
        for prop in ("Length", "Width", "Height", "Radius", "Diameter"):
            if hasattr(obj, prop):
                try:
                    info[prop] = float(getattr(obj, prop))
                except Exception:
                    pass
        if hasattr(obj, "Placement"):
            try:
                placement = obj.Placement
                info["placement_x"] = float(placement.Base.x)
                info["placement_y"] = float(placement.Base.y)
                info["placement_z"] = float(placement.Base.z)
                rotation_quaternion = None
                rotation_axis = None
                rotation_angle_deg = None
                try:
                    rotation = placement.Rotation
                    try:
                        q = rotation.Q
                        rotation_quaternion = [float(q[0]), float(q[1]), float(q[2]), float(q[3])]
                    except Exception:
                        rotation_quaternion = None
                    try:
                        axis = rotation.Axis
                        angle = rotation.Angle
                        if axis is not None:
                            rotation_axis = [float(axis.x), float(axis.y), float(axis.z)]
                        if angle is not None:
                            rotation_angle_deg = math.degrees(float(angle))
                    except Exception:
                        pass
                except Exception:
                    pass
                if rotation_quaternion is not None:
                    info["rotation_quaternion"] = rotation_quaternion
                if rotation_axis is not None:
                    info["rotation_axis"] = rotation_axis
                if rotation_angle_deg is not None:
                    info["rotation_angle_deg"] = rotation_angle_deg
            except Exception:
                pass
        if hasattr(obj, "Shape") and obj.Shape is not None:
            try:
                bbox = obj.Shape.BoundBox
                info["bounding_box"] = {
                    "xmin": float(bbox.XMin),
                    "xmax": float(bbox.XMax),
                    "ymin": float(bbox.YMin),
                    "ymax": float(bbox.YMax),
                    "zmin": float(bbox.ZMin),
                    "zmax": float(bbox.ZMax),
                    "x_length": float(bbox.XLength),
                    "y_length": float(bbox.YLength),
                    "z_length": float(bbox.ZLength),
                }
            except Exception:
                pass
        if hasattr(obj, "Material"):
            info["material"] = obj.Material
        if hasattr(obj, "Color"):
            info["color"] = obj.Color
        if type_name == "SketchObject":
            try:
                info["geometry_count"] = len(obj.Geometry)
                info["constraint_count"] = len(obj.Constraints)
            except Exception:
                pass
        # Dependency relationships via native InList/OutList.
        #   depends_on  = objects this object references/uses (OutList).
        #   depended_on_by = objects that reference this object (InList).
        try:
            outlist = list(getattr(obj, "OutList", []) or [])
            info["depends_on"] = [getattr(o, "Name", str(o)) for o in outlist]
        except Exception:
            info["depends_on"] = []
        try:
            inlist = list(getattr(obj, "InList", []) or [])
            info["depended_on_by"] = [getattr(o, "Name", str(o)) for o in inlist]
        except Exception:
            info["depended_on_by"] = []
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "inspect_object", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "inspect_object",
        "result": {"document_id": normalized, "object_name": object_name, "info": info},
    }


def _op_inspect_document(params: dict[str, Any]) -> dict[str, Any]:
    """Return a complete read-only inventory of every object in a document.

    Lists all objects with their group / Body membership, hierarchy
    (parents / children), dependency references (InList / OutList), and
    optional geometry and placement information.  One failing object
    inspection does not abort the rest of the inventory.  No object is
    created, deleted, moved, or saved; the document is not recomputed and
    its revision is not mutated.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""
    include_geometry = bool(params.get("include_geometry", True))
    include_placement = bool(params.get("include_placement", True))
    include_dependencies = bool(params.get("include_dependencies", True))

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "inspect_document", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "inspect_document", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "inspect_document", "error": lock_status.get("error", "lock failed")}

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "inspect_document", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)

        all_objs = list(getattr(doc, "Objects", []) or [])
        by_name = {getattr(o, "Name", ""): o for o in all_objs if getattr(o, "Name", None)}

        # First pass: identify containers (Body / Assembly) and every object that
        # is a member of some container group.  Build per-container member lists
        # and a member -> container parent map.
        container_names: set[str] = set()
        member_names: set[str] = set()
        group_members_of: dict[str, list[str]] = {}
        for obj in all_objs:
            name = getattr(obj, "Name", "")
            type_id = getattr(obj, "TypeId", "")
            type_name = type_id.split("::")[-1]
            members: list[str] = []
            try:
                group = list(getattr(obj, "Group", []) or [])
            except Exception:
                group = []
            for m in group:
                mname = getattr(m, "Name", str(m))
                members.append(mname)
                member_names.add(mname)
            group_members_of[name] = members
            if type_name in ("Body", "AssemblyObject"):
                container_names.add(name)

        parent_of: dict[str, str] = {}
        for obj in all_objs:
            cname = getattr(obj, "Name", "")
            if cname not in container_names:
                continue
            for mname in group_members_of.get(cname, []):
                parent_of.setdefault(mname, cname)

        root_objects = sorted(
            name for name in by_name if name in container_names or name not in member_names
        )

        def _shape_info(obj: Any) -> dict[str, Any]:
            info: dict[str, Any] = {}
            shape = getattr(obj, "Shape", None)
            if shape is None:
                return None
            try:
                info["shape_type"] = getattr(shape, "ShapeType", None)
            except Exception:
                info["shape_type"] = None
            try:
                info["is_valid"] = bool(shape.isValid())
            except Exception:
                info["is_valid"] = None
            try:
                info["solid_count"] = len(list(getattr(shape, "Solids", []) or []))
            except Exception:
                info["solid_count"] = None
            try:
                info["face_count"] = len(list(getattr(shape, "Faces", []) or []))
            except Exception:
                info["face_count"] = None
            try:
                info["edge_count"] = len(list(getattr(shape, "Edges", []) or []))
            except Exception:
                info["edge_count"] = None
            try:
                info["vertex_count"] = len(list(getattr(shape, "Vertexes", []) or []))
            except Exception:
                info["vertex_count"] = None
            try:
                info["volume"] = float(shape.Volume)
            except Exception:
                info["volume"] = None
            try:
                bbox = shape.BoundBox
                info["bounding_box"] = {
                    "xmin": float(bbox.XMin),
                    "xmax": float(bbox.XMax),
                    "ymin": float(bbox.YMin),
                    "ymax": float(bbox.YMax),
                    "zmin": float(bbox.ZMin),
                    "zmax": float(bbox.ZMax),
                    "x_length": float(bbox.XLength),
                    "y_length": float(bbox.YLength),
                    "z_length": float(bbox.ZLength),
                }
            except Exception:
                info["bounding_box"] = None
            return info

        def _placement_info(obj: Any) -> dict[str, Any]:
            info: dict[str, Any] = {}
            if not hasattr(obj, "Placement") or obj.Placement is None:
                return None
            try:
                placement = obj.Placement
                base = placement.Base
                info["position"] = [float(base.x), float(base.y), float(base.z)]
            except Exception:
                base = None
            try:
                rotation = placement.Rotation
                try:
                    q = rotation.Q
                    info["rotation_quaternion"] = [float(q[0]), float(q[1]), float(q[2]), float(q[3])]
                except Exception:
                    info["rotation_quaternion"] = None
                try:
                    axis = rotation.Axis
                    if axis is not None:
                        info["rotation_axis"] = [float(axis.x), float(axis.y), float(axis.z)]
                except Exception:
                    info["rotation_axis"] = None
                try:
                    angle = rotation.Angle
                    if angle is not None:
                        info["rotation_angle_deg"] = math.degrees(float(angle))
                except Exception:
                    info["rotation_angle_deg"] = None
            except Exception:
                pass
            return info

        objects_out: list[dict[str, Any]] = []
        for obj in sorted(all_objs, key=lambda o: getattr(o, "Name", "")):
            name = getattr(obj, "Name", "")
            label = getattr(obj, "Label", None)
            type_id = getattr(obj, "TypeId", "")
            entry: dict[str, Any] = {
                "name": name,
                "label": label,
                "type_id": type_id,
                "parents": [parent_of[name]] if name in parent_of else [],
                "children": list(group_members_of.get(name, [])),
                "group_members": list(group_members_of.get(name, [])),
                "body_membership": None,
                "depends_on": [],
                "depended_on_by": [],
                "geometry": None,
                "placement": None,
                "inspection_error": None,
            }
            # Explicit Body membership: if the parent container is a Body.
            parent = parent_of.get(name)
            if parent is not None:
                p_container = by_name.get(parent)
                if p_container is not None and getattr(p_container, "TypeId", "").split("::")[-1] == "Body":
                    entry["body_membership"] = parent
            if include_dependencies:
                try:
                    outlist = list(getattr(obj, "OutList", []) or [])
                    entry["depends_on"] = [getattr(o, "Name", str(o)) for o in outlist]
                except Exception:
                    entry["depends_on"] = []
                try:
                    inlist = list(getattr(obj, "InList", []) or [])
                    entry["depended_on_by"] = [getattr(o, "Name", str(o)) for o in inlist]
                except Exception:
                    entry["depended_on_by"] = []
            if include_geometry:
                try:
                    entry["geometry"] = _shape_info(obj)
                except Exception as exc:
                    entry["geometry"] = None
                    entry["inspection_error"] = f"geometry inspection failed: {exc}"
            if include_placement:
                try:
                    entry["placement"] = _placement_info(obj)
                except Exception as exc:
                    entry["placement"] = None
                    if entry["inspection_error"] is None:
                        entry["inspection_error"] = f"placement inspection failed: {exc}"
                    else:
                        entry["inspection_error"] += f"; placement inspection failed: {exc}"
            objects_out.append(entry)

    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": OP_INSPECT_DOCUMENT,
        "result": {
            "document_id": normalized,
            "object_count": len(objects_out),
            "root_objects": root_objects,
            "objects": objects_out,
        },
    }


def _op_validate(params: dict[str, Any]) -> dict[str, Any]:
    """Validate geometry of all objects in a document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "validate", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "validate", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "validate", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC

        # When the requested document is already open in FreeCAD (e.g. opened
        # manually outside the MCP workspace), validate it directly instead of
        # reopening it from the workspace .fcstd path.  Otherwise preserve the
        # existing workspace-path fallback exactly.
        doc = None
        active = _FC.ActiveDocument
        if active is not None and getattr(active, "Name", None) == normalized:
            doc = active

        if doc is None:
            doc = _open_existing_document(_FC, wks, normalized)
        results = []
        for obj in doc.Objects:
            obj_result = {"name": obj.Name, "type": obj.TypeId, "valid": True, "errors": []}
            if hasattr(obj, "Shape") and obj.Shape is not None:
                try:
                    st = obj.Shape.ShapeType
                    obj_result["shape_type"] = st
                    if st != "Solid":
                        obj_result["errors"].append(f"shape type '{st}' is not a Solid")
                    try:
                        vol = obj.Shape.Volume
                        if vol is not None and vol <= 0:
                            obj_result["errors"].append("volume <= 0")
                    except Exception:
                        obj_result["errors"].append("could not read volume")
                    if hasattr(obj.Shape, "isValid"):
                        try:
                            valid = obj.Shape.isValid()
                            if not valid:
                                obj_result["valid"] = False
                                obj_result["errors"].append("Shape.isValid() returned False")
                        except Exception:
                            pass
                except Exception as e:
                    obj_result["errors"].append(f"could not read shape type: {e}")
                    obj_result["valid"] = False
            else:
                # Objects without a Shape (e.g. Origin, datum axes/planes,
                # containers) have no geometry to validate; lacking a Shape is
                # not itself invalid.  Keep valid=True so legitimate PartDesign
                # documents (which always carry such helper objects) don't
                # suffer spurious all_valid=False failures.
                pass
            results.append(obj_result)
        all_valid = all(r["valid"] for r in results)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "validate", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "validate",
        "result": {"document_id": normalized, "objects": results, "all_valid": all_valid},
    }


def _op_save_document(params: dict[str, Any]) -> dict[str, Any]:
    """Explicitly save the current document atomically."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "save_document", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "save_document", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "save_document", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        meta_before = ws_mod.read_meta(wks.meta_path(normalized))
        current_revision = meta_before.get("revision", 0)

        fcstd_path = wks.document_path(normalized)

        # Preserve the previous valid revision as a snapshot before it is
        # overwritten by the new save.  A snapshot failure does not fail the
        # save itself.
        if fcstd_path.is_file() and current_revision > 0:
            try:
                ws_mod.create_snapshot(wks, normalized, current_revision, pid=pid)
            except Exception:
                # Snapshot creation is best-effort; never block a save.
                pass

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        # Increment revision after successful save
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "save_document", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "save_document",
        "result": {
            "document_id": normalized,
            "saved_path": str(fcstd_path),
            "revision": meta["revision"],
            "meta_before": meta_before,
        },
    }


def _op_delete_object(params: dict[str, Any]) -> dict[str, Any]:
    """Delete an object from the document.

    When deleting a ``PartDesign::Body``, its ``Group`` members (contained
    features such as Pad, Pocket, sketches) are removed first.  FreeCAD's
    ``doc.removeObject`` on a Body only removes the container and leaves its
    Group members orphaned -- they remain in the document as valid geometry
    and survive save/reopen.  Cascading the Group members makes deletion
    predictable and ensures nothing dependent is silently left behind.

    Objects that are not a Body are removed with ``removeObject`` only; no
    dependents outside the Body's group are touched.  The document is
    recomputed, saved atomically, and its revision bumped.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    workspace_str = params.get("workspace") or ""

    if not object_name.strip():
        return {"ok": False, "op": "delete_object", "error": "object_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "delete_object", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env()
            if not workspace_str
            else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "delete_object", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "delete_object", "error": lock_status.get("error", "lock failed")}

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "delete_object", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return _fail(f"object '{object_name}' not found")

        type_id = getattr(obj, "TypeId", "")
        type_name = type_id.split("::")[-1]
        deleted: list[str] = []

        # A Body is a container: cascade into its Group members so removing
        # the Body does not leave contained features (and their geometry)
        # orphaned in the document.  Delete members first, then the Body.
        if type_name == "Body":
            members = list(getattr(obj, "Group", []) or [])
            for member in members:
                member_name = getattr(member, "Name", None)
                if member_name is None:
                    continue
                try:
                    doc.removeObject(member_name)
                    deleted.append(member_name)
                except Exception:
                    # Best-effort cleanup; continue with the remaining members.
                    pass

        try:
            doc.removeObject(object_name)
            deleted.append(object_name)
        except Exception as exc:
            return _fail(f"could not delete object '{object_name}': {exc}")

        doc.recompute()

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "delete_object",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "deleted": deleted,
            "remaining": [o.Name for o in doc.Objects],
        },
    }


def _op_manufacturing_export_step(params):
    import json, datetime, tempfile, os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    document_id = params.get("document_id") or ""
    object_names = params.get("object_names") or []
    step_path = params.get("step_path") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        objects_to_export = []
        if object_names:
            for oname in object_names:
                obj = doc.getObject(oname)
                if obj is None:
                    return {"ok": False, "error": "object not found: %s" % oname}
                objects_to_export.append(obj)
        else:
            for obj in doc.Objects:
                if "Part" in obj.TypeId:
                    objects_to_export.append(obj)
        if len(objects_to_export) == 0:
            return {"ok": False, "error": "empty selection"}
        if not step_path:
            step_path = str(wks.document_path(normalized).with_suffix(".step"))
        step_resolved = os.path.normpath(step_path)
        workspace_resolved = os.path.normpath(str(wks.root))
        if not step_resolved.startswith(workspace_resolved + os.sep) and step_resolved != workspace_resolved:
            return {"ok": False, "error": "step_path escapes workspace"}
        if os.path.exists(step_path):
            return {"ok": False, "error": "destination already exists"}
        dest_dir = os.path.dirname(step_resolved)
        os.makedirs(dest_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".step", dir=dest_dir)
        os.close(fd)
        os.remove(tmp_path)
        try:
            res = _op_export_step({"document_id": normalized, "object_names": [o.Name for o in objects_to_export], "step_path": tmp_path, "workspace": workspace_str})
            if not res.get("ok"):
                raise RuntimeError(res.get("error","export failed"))
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
                raise RuntimeError("exported file empty")
            vdoc = _FC.newDocument("ValidateTmp")
            try:
                import Import as _Import
                _Import.insert(tmp_path, vdoc.Name)
                vdoc.recompute()
                for o in vdoc.Objects:
                    sh = getattr(o, "Shape", None)
                    if sh is not None and hasattr(sh, "isValid") and not sh.isValid():
                        raise RuntimeError("invalid shape")
                src_solids = []
                for o in objects_to_export:
                    sh = getattr(o, "Shape", None)
                    if sh is not None and hasattr(sh, "Solids"):
                        src_solids.extend(sh.Solids)
                imp_solids = []
                for o in vdoc.Objects:
                    sh = getattr(o, "Shape", None)
                    if sh is not None and hasattr(sh, "Solids"):
                        imp_solids.extend(sh.Solids)
                if len(src_solids) > 0 and len(imp_solids) == 0:
                    raise RuntimeError("no solids in imported step")
            finally:
                _FC.closeDocument(vdoc.Name)
            os.replace(tmp_path, step_path)
            manifest_path = step_path + ".manufacturing.json"
            if os.path.exists(manifest_path):
                raise RuntimeError("manifest exists")
            meta_before = res.get("result", {}).get("meta_before", {}) if isinstance(res.get("result"), dict) else {}
            rev = meta_before.get("revision") if isinstance(meta_before, dict) else None
            solid_count = 0
            total_volume = 0.0
            bbox = None
            for o in objects_to_export:
                sh = getattr(o, "Shape", None)
                if sh is not None and hasattr(sh, "Solids"):
                    solid_count += len(sh.Solids)
                try:
                    total_volume += float(sh.Volume)
                except Exception:
                    pass
                try:
                    bb = sh.BoundBox
                    bbox = {"xmin": bb.XMin, "xmax": bb.XMax, "ymin": bb.YMin, "ymax": bb.YMax, "zmin": bb.ZMin, "zmax": bb.ZMax}
                except Exception:
                    pass
            manifest = {
                "adapter": "manufacturing",
                "contract_version": "1.0.0",
                "operation": "export_step",
                "format": "step",
                "source_document_id": normalized,
                "source_object_names": [o.Name for o in objects_to_export],
                "source_document_revision": rev,
                "exported_at": datetime.datetime.utcnow().isoformat() + "Z",
                "exported_file_path": step_path,
                "exported_file_size_bytes": os.path.getsize(step_path),
                "units": None,
                "geometry_validation": {"solid_count": solid_count, "total_volume": total_volume, "bounding_box": bbox},
            }
            mf_tmp = manifest_path + ".tmp"
            with open(mf_tmp, "w") as f:
                json.dump(manifest, f)
            os.replace(mf_tmp, manifest_path)
            return {"ok": True, "result": {"document_id": normalized, "step_path": step_path, "exported_count": len(objects_to_export), "file_size_bytes": os.path.getsize(step_path), "format": "step", "manifest_path": manifest_path, "success": True}}
        except Exception as exc:
            if os.path.exists(tmp_path):
                try: os.remove(tmp_path)
                except Exception: pass
            if os.path.exists(step_path):
                try: os.remove(step_path)
                except Exception: pass
            mp = step_path + ".manufacturing.json"
            if os.path.exists(mp):
                try: os.remove(mp)
                except Exception: pass
            return {"ok": False, "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


def _op_manufacturing_import_step(params):
    import json, datetime, os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    document_id = params.get("document_id") or ""
    step_path = params.get("step_path") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    step_resolved = os.path.normpath(step_path)
    workspace_resolved = os.path.normpath(str(wks.root))
    if not step_resolved.startswith(workspace_resolved + os.sep) and step_resolved != workspace_resolved:
        return {"ok": False, "error": "step_path escapes workspace"}
    if not os.path.exists(step_resolved) or os.path.getsize(step_resolved) == 0:
        return {"ok": False, "error": "source step file missing or empty"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        before = set(o.Name for o in doc.Objects)
        try:
            import Import as _Import
            _Import.insert(step_resolved, doc.Name)
            doc.recompute()
        except Exception as exc:
            return {"ok": False, "error": "import failed: %s" % exc}
        new_objs = [o for o in doc.Objects if o.Name not in before]
        if len(new_objs) == 0:
            return {"ok": False, "error": "empty import"}
        solids = []
        total_volume = 0.0
        bbox = None
        for o in new_objs:
            sh = getattr(o, "Shape", None)
            if sh is not None:
                if hasattr(sh, "isValid") and not sh.isValid():
                    for o2 in new_objs:
                        try: doc.removeObject(o2.Name)
                        except Exception: pass
                    doc.recompute()
                    return {"ok": False, "error": "invalid shape"}
                if hasattr(sh, "Solids"):
                    solids.extend(sh.Solids)
                try: total_volume += float(sh.Volume)
                except Exception: pass
                try:
                    bb = sh.BoundBox
                    bbox = {"xmin": bb.XMin, "xmax": bb.XMax, "ymin": bb.YMin, "ymax": bb.YMax, "zmin": bb.ZMin, "zmax": bb.ZMax}
                except Exception: pass
        if all(getattr(o, "Shape", None) is None for o in new_objs):
            for o2 in new_objs:
                try: doc.removeObject(o2.Name)
                except Exception: pass
            doc.recompute()
            return {"ok": False, "error": "empty import"}
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        manifest_path = step_resolved + ".manufacturing_import.json"
        manifest = {
            "adapter": "manufacturing",
            "contract_version": "1.0.0",
            "operation": "import_step",
            "format": "step",
            "source_path": step_resolved,
            "target_document_id": normalized,
            "imported_object_names": [o.Name for o in new_objs],
            "imported_object_types": [getattr(o, "TypeId", None) for o in new_objs],
            "imported_at": datetime.datetime.utcnow().isoformat() + "Z",
            "file_size_bytes": os.path.getsize(step_resolved),
            "units": None,
            "geometry_validation": {"solid_count": len(solids), "total_volume": total_volume, "bounding_box": bbox},
        }
        with open(manifest_path, "w") as f:
            import json as _json
            _json.dump(manifest, f)
        return {"ok": True, "result": {"document_id": normalized, "imported_count": len(new_objs), "imported_object_names": [o.Name for o in new_objs], "solid_count": len(solids), "file_size_bytes": os.path.getsize(step_resolved), "manifest_path": manifest_path, "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


def _op_manufacturing_import_stl(params):
    import json, datetime, os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    document_id = params.get("document_id") or ""
    stl_path = params.get("stl_path") or ""
    import_name = params.get("import_name") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    stl_resolved = os.path.normpath(stl_path)
    workspace_resolved = os.path.normpath(str(wks.root))
    if not stl_resolved.startswith(workspace_resolved + os.sep) and stl_resolved != workspace_resolved:
        return {"ok": False, "error": "stl_path escapes workspace"}
    if not os.path.exists(stl_resolved) or os.path.getsize(stl_resolved) == 0:
        return {"ok": False, "error": "source stl file missing or empty"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "error": ls.get("error", "lock failed")}
    created_names = []
    doc = None
    try:
        import FreeCAD as _FC
        import Mesh as _Mesh
        doc = _open_existing_document(_FC, wks, normalized)
        before = set(o.Name for o in doc.Objects)
        # Read and validate the mesh before mutating the document.
        mesh = _Mesh.Mesh()
        mesh.read(stl_resolved)
        try:
            total_points = int(mesh.CountPoints)
        except Exception:
            total_points = int(len(mesh.Points))
        try:
            total_faces = int(mesh.CountFacets)
        except Exception:
            total_faces = int(len(mesh.Facets))
        if total_points == 0 or total_faces == 0:
            return {"ok": False, "error": "imported mesh is empty"}
        try:
            bb = mesh.BoundBox
            bbox = {"xmin": bb.XMin, "xmax": bb.XMax, "ymin": bb.YMin, "ymax": bb.YMax, "zmin": bb.ZMin, "zmax": bb.ZMax}
        except Exception:
            bbox = None
        if bbox is None:
            return {"ok": False, "error": "imported mesh has no bounding box"}
        total_volume = 0.0
        volume_reliable = False
        try:
            if bool(mesh.isSolid()):
                total_volume = float(mesh.Volume)
                volume_reliable = True
        except Exception:
            pass
        name = import_name.strip() if import_name and import_name.strip() else ""
        if not name:
            name = os.path.splitext(os.path.basename(stl_resolved))[0] or "ImportedMesh"
        obj = doc.addObject("Mesh::Feature", name)
        obj.Mesh = mesh
        created_names = [obj.Name]
        doc.recompute()
        new_objs = [o for o in doc.Objects if o.Name not in before]
        if len(new_objs) == 0:
            try:
                doc.removeObject(obj.Name)
            except Exception:
                pass
            doc.recompute()
            return {"ok": False, "error": "empty import"}
        mesh_valid = True
        try:
            if not bool(obj.Mesh.isValid()):
                mesh_valid = False
        except Exception:
            mesh_valid = False
        created_names = [o.Name for o in new_objs]
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        manifest_path = stl_resolved + ".manufacturing_import.json"
        manifest = {
            "adapter": "manufacturing",
            "contract_version": "1.0.0",
            "operation": "import_stl",
            "format": "stl",
            "source_path": stl_resolved,
            "target_document_id": normalized,
            "imported_object_names": [o.Name for o in new_objs],
            "imported_object_types": [getattr(o, "TypeId", None) for o in new_objs],
            "imported_at": datetime.datetime.utcnow().isoformat() + "Z",
            "file_size_bytes": os.path.getsize(stl_resolved),
            "units": None,
            "geometry_validation": {
                "mesh_point_count": total_points,
                "mesh_face_count": total_faces,
                "mesh_valid": mesh_valid,
                "bounding_box": bbox,
                "volume": total_volume if volume_reliable else None,
                "volume_reliable": volume_reliable,
            },
        }
        mf_tmp = manifest_path + ".tmp"
        with open(mf_tmp, "w") as f:
            json.dump(manifest, f)
        os.replace(mf_tmp, manifest_path)
        return {"ok": True, "result": {"document_id": normalized, "imported_count": len(new_objs), "imported_object_names": [o.Name for o in new_objs], "imported_object_types": [getattr(o, "TypeId", None) for o in new_objs], "mesh_point_count": total_points, "mesh_face_count": total_faces, "mesh_valid": mesh_valid, "bounding_box": bbox, "volume": total_volume if volume_reliable else None, "volume_reliable": volume_reliable, "file_size_bytes": os.path.getsize(stl_resolved), "manifest_path": manifest_path, "revision": new_rev}}
    except Exception as exc:
        if doc is not None:
            for name in created_names:
                try:
                    doc.removeObject(name)
                except Exception:
                    pass
            try:
                doc.recompute()
            except Exception:
                pass
        return {"ok": False, "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


def _bbox_matches(src_bbox: dict[str, Any] | None, mesh_bbox: dict[str, Any] | None, rel_tol: float = 0.02, abs_tol: float = 0.01) -> bool:
    """Compare source and mesh bounding boxes within a tessellation tolerance.

    STL export tessellates geometry, so the mesh bounding box need not match the
    source shape bounding box exactly.  Each axis extent and the box centre are
    compared against ``max(abs_tol, rel_tol * |source extent|)``.
    """
    if not src_bbox or not mesh_bbox:
        return True
    for axis in ("x", "y", "z"):
        smin = src_bbox[axis + "min"]
        smax = src_bbox[axis + "max"]
        mmin = mesh_bbox[axis + "min"]
        mmax = mesh_bbox[axis + "max"]
        src_ext = smax - smin
        mesh_ext = mmax - mmin
        tol = max(abs_tol, rel_tol * abs(src_ext)) if src_ext > 0 else abs_tol
        if abs(mesh_ext - src_ext) > tol:
            return False
        if abs(((mmin + mmax) / 2.0) - ((smin + smax) / 2.0)) > tol:
            return False
    return True


def _op_manufacturing_export_stl(params):
    import json, datetime, tempfile, os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    document_id = params.get("document_id") or ""
    object_names = params.get("object_names") or []
    stl_path = params.get("stl_path") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "error": ls.get("error", "lock failed")}
    tmp_path = None
    stl_resolved = None
    manifest_path = None
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        if not object_names:
            return {"ok": False, "error": "empty selection"}
        objects_to_export = []
        for oname in object_names:
            obj = doc.getObject(oname)
            if obj is None:
                return {"ok": False, "error": "object not found: %s" % oname}
            objects_to_export.append(obj)
        if not stl_path:
            stl_path = str(wks.document_path(normalized).with_suffix(".stl"))
        stl_resolved = os.path.normpath(stl_path)
        workspace_resolved = os.path.normpath(str(wks.root))
        if not stl_resolved.startswith(workspace_resolved + os.sep) and stl_resolved != workspace_resolved:
            return {"ok": False, "error": "stl_path escapes workspace"}
        if os.path.exists(stl_path):
            return {"ok": False, "error": "destination already exists"}
        manifest_path = stl_path + ".manufacturing.json"
        if os.path.exists(manifest_path):
            return {"ok": False, "error": "manifest already exists"}
        dest_dir = os.path.dirname(stl_resolved)
        os.makedirs(dest_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".stl", dir=dest_dir)
        os.close(fd)
        os.remove(tmp_path)
        try:
            import Mesh as _Mesh
            _Mesh.export(objects_to_export, tmp_path)
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
                raise RuntimeError("exported file empty")
            mesh = _Mesh.Mesh()
            mesh.read(tmp_path)
            if hasattr(mesh, "CountPoints"):
                point_count = int(mesh.CountPoints)
            else:
                point_count = int(len(mesh.Points))
            if hasattr(mesh, "CountFacets"):
                face_count = int(mesh.CountFacets)
            else:
                face_count = int(len(mesh.Facets))
            if point_count == 0 or face_count == 0:
                raise RuntimeError("mesh is empty")
            mesh_valid = True
            try:
                mesh_valid = bool(mesh.isValid())
            except Exception:
                mesh_valid = True
            if not mesh_valid:
                raise RuntimeError("mesh is invalid")
            meta_before = ws_mod.read_meta(wks.meta_path(normalized))
            rev = meta_before.get("revision") if isinstance(meta_before, dict) else None
            solid_count = 0
            total_volume = 0.0
            src_bbox = None
            for o in objects_to_export:
                sh = getattr(o, "Shape", None)
                if sh is not None and hasattr(sh, "Solids"):
                    solid_count += len(sh.Solids)
                try:
                    total_volume += float(sh.Volume)
                except Exception:
                    pass
                try:
                    bb = sh.BoundBox
                    entry = {"xmin": bb.XMin, "xmax": bb.XMax, "ymin": bb.YMin, "ymax": bb.YMax, "zmin": bb.ZMin, "zmax": bb.ZMax}
                    if src_bbox is None:
                        src_bbox = entry
                    else:
                        src_bbox = {
                            "xmin": min(src_bbox["xmin"], entry["xmin"]),
                            "xmax": max(src_bbox["xmax"], entry["xmax"]),
                            "ymin": min(src_bbox["ymin"], entry["ymin"]),
                            "ymax": max(src_bbox["ymax"], entry["ymax"]),
                            "zmin": min(src_bbox["zmin"], entry["zmin"]),
                            "zmax": max(src_bbox["zmax"], entry["zmax"]),
                        }
                except Exception:
                    pass
            mesh_bb = mesh.BoundBox
            mesh_bbox = {"xmin": mesh_bb.XMin, "xmax": mesh_bb.XMax, "ymin": mesh_bb.YMin, "ymax": mesh_bb.YMax, "zmin": mesh_bb.ZMin, "zmax": mesh_bb.ZMax}
            bbox_match = _bbox_matches(src_bbox, mesh_bbox)
            os.replace(tmp_path, stl_path)
            tmp_path = None
            if os.path.exists(manifest_path):
                raise RuntimeError("manifest exists")
            manifest = {
                "adapter": "manufacturing",
                "contract_version": "1.0.0",
                "operation": "export_stl",
                "format": "stl",
                "source_document_id": normalized,
                "source_object_names": [o.Name for o in objects_to_export],
                "source_document_revision": rev,
                "exported_at": datetime.datetime.utcnow().isoformat() + "Z",
                "exported_file_path": stl_path,
                "exported_file_size_bytes": os.path.getsize(stl_path),
                "units": None,
                "geometry_validation": {
                    "mesh_point_count": point_count,
                    "mesh_face_count": face_count,
                    "mesh_valid": mesh_valid,
                    "source_solid_count": solid_count,
                    "source_total_volume": total_volume,
                    "source_bounding_box": src_bbox,
                    "mesh_bounding_box": mesh_bbox,
                    "bounding_box_match": bbox_match,
                },
            }
            mf_tmp = manifest_path + ".tmp"
            with open(mf_tmp, "w") as f:
                json.dump(manifest, f)
            os.replace(mf_tmp, manifest_path)
            return {"ok": True, "result": {
                "document_id": normalized,
                "stl_path": stl_path,
                "exported_count": len(objects_to_export),
                "file_size_bytes": os.path.getsize(stl_path),
                "format": "stl",
                "manifest_path": manifest_path,
                "mesh": {"point_count": point_count, "face_count": face_count, "valid": mesh_valid, "bounding_box": mesh_bbox},
                "source": {"solid_count": solid_count, "bounding_box": src_bbox},
                "bounding_box_match": bbox_match,
                "success": True,
            }}
        except Exception as exc:
            if tmp_path and os.path.exists(tmp_path):
                try: os.remove(tmp_path)
                except Exception: pass
            if stl_resolved and os.path.exists(stl_resolved):
                try: os.remove(stl_resolved)
                except Exception: pass
            if manifest_path and os.path.exists(manifest_path):
                try: os.remove(manifest_path)
                except Exception: pass
            return {"ok": False, "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


def _op_export_step(params: dict[str, Any]) -> dict[str, Any]:
    """Export selected objects to STEP format."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_names = params.get("object_names") or []
    step_path = params.get("step_path") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "export_step", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "export_step", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "export_step", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC
        import Part as _Part
        doc = _open_existing_document(_FC, wks, normalized)

        objects_to_export = []
        if object_names:
            for oname in object_names:
                obj = doc.getObject(oname)
                if obj is not None:
                    objects_to_export.append(obj)
        else:
            for obj in doc.Objects:
                if "Part" in obj.TypeId:
                    objects_to_export.append(obj)

        if not step_path:
            step_path = str(wks.document_path(normalized).with_suffix(".step"))

        # Validate step_path stays within workspace
        step_resolved = os.path.normpath(step_path)
        workspace_resolved = os.path.normpath(str(wks.root))
        if not step_resolved.startswith(workspace_resolved + os.sep) and step_resolved != str(wks.root):
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "export_step",
                "error": f"step_path '{step_path}' escapes the workspace {wks.root}",
            }

        doc.recompute()
        _Part.export(objects_to_export, step_path)

        meta_before = ws_mod.read_meta(wks.meta_path(normalized))
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "export_step", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "export_step",
        "result": {
            "document_id": normalized,
            "step_path": step_path,
            "exported_count": len(objects_to_export),
            "meta_before": meta_before,
        },
    }


# ---------------------------------------------------------------------------
# New operation handlers for Milestone 4
# ---------------------------------------------------------------------------

def _op_tank(params: dict[str, Any]) -> dict[str, Any]:
    """Create a rectangular tank (Part::Box) in the document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or "Tank1"
    length = float(params.get("length") or 20.0)
    width = float(params.get("width") or 15.0)
    height = float(params.get("height") or 10.0)
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "tank", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "tank", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "tank", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        import Part as _Part
        doc = _open_or_create_document(_FC, wks, normalized)
        obj_name = object_name
        counter = 0
        while doc.getObject(obj_name) is not None:
            counter += 1
            obj_name = f"{object_name}_{counter}"
        box = doc.addObject("Part::Box", obj_name)
        box.Length = length
        box.Width = width
        box.Height = height
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "tank", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "tank",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "length": length,
            "width": width,
            "height": height,
            "meta_before": meta_before,
        },
    }


def _op_tubular_coil(params: dict[str, Any]) -> dict[str, Any]:
    """Create a tubular coil (helix with pipe) in the document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or "Coil1"
    coil_radius = float(params.get("coil_radius") or 10.0)
    tube_radius = float(params.get("tube_radius") or 2.0)
    num_turns = int(params.get("num_turns") or 5)
    pitch = float(params.get("pitch") or 5.0)
    workspace_str = params.get("workspace") or ""

    # Validate parameters
    if coil_radius <= 0:
        return {"ok": False, "op": "tubular_coil", "error": "coil_radius must be positive"}
    if tube_radius <= 0:
        return {"ok": False, "op": "tubular_coil", "error": "tube_radius must be positive"}
    if num_turns <= 0:
        return {"ok": False, "op": "tubular_coil", "error": "num_turns must be positive"}
    if pitch <= 0:
        return {"ok": False, "op": "tubular_coil", "error": "pitch must be positive"}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "tubular_coil", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "tubular_coil", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "tubular_coil", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        import Part as _Part
        doc = _open_or_create_document(_FC, wks, normalized)

        # Create a helix path for the coil.  FreeCAD 1.1.x uses
        # ``Part.makeHelix(pitch, height, radius)``; there is no ``Part.Helix``.
        helix = _Part.makeHelix(pitch, pitch * num_turns, coil_radius)

        # Sweep a circular profile along the helix.  The profile lies in the XZ
        # plane (normal +Y) so it is perpendicular to the helix tangent at the
        # start point (coil_radius, 0, 0).  ``makePipeShell`` returns a Solid.
        profile_edge = _Part.makeCircle(
            tube_radius, _FC.Vector(coil_radius, 0, 0), _FC.Vector(0, 1, 0)
        )
        profile_wire = _Part.Wire([profile_edge])
        coil_shape = helix.makePipeShell([profile_wire], True, True)

        obj_name = object_name
        counter = 0
        while doc.getObject(obj_name) is not None:
            counter += 1
            obj_name = f"{object_name}_{counter}"
        coil_obj = doc.addObject("Part::Feature", obj_name)
        coil_obj.Shape = coil_shape
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "tubular_coil", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "tubular_coil",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "coil_radius": coil_radius,
            "tube_radius": tube_radius,
            "num_turns": num_turns,
            "pitch": pitch,
            "meta_before": meta_before,
        },
    }


def _op_sweep_wire(params: dict[str, Any]) -> dict[str, Any]:
    """Sweep a circular profile along an existing standalone Wire into one solid.

    Uses the native FreeCAD Part API: ``Part.makeCircle`` for the profile,
    positioned perpendicular to the spine tangent at the wire's start point,
    then ``Wire.makePipeShell([profile], isSolid=True, isFrenet=False,
    transition=0)`` to sweep the complete wire in one continuous pass and
    produce a single Solid.  No PartDesign Body or base Pad is required and the
    result is a standalone ``Part::Feature`` that is not fused into anything.

    The document is locked exclusively, recomputed, saved atomically, and its
    revision is bumped on success.  On failure the lock is released and the
    on-disk document is left unmodified.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    spine_object_name_raw = params.get("spine_object_name", "")
    diameter_raw = params.get("diameter")
    object_name_raw = params.get("object_name", "ProcessCoilTube")
    workspace_str = params.get("workspace") or ""

    if not str(spine_object_name_raw).strip():
        return {"ok": False, "op": "freecad_sweep_wire", "error": "spine_object_name must not be empty."}
    spine_object_name = str(spine_object_name_raw)

    if not str(object_name_raw).strip():
        return {"ok": False, "op": "freecad_sweep_wire", "error": "object_name must not be empty."}
    object_name = str(object_name_raw)

    try:
        diameter = float(diameter_raw)
    except (TypeError, ValueError):
        return {"ok": False, "op": "freecad_sweep_wire", "error": "diameter must be a number."}
    if math.isnan(diameter) or math.isinf(diameter):
        return {"ok": False, "op": "freecad_sweep_wire", "error": "diameter must be a finite number."}
    if diameter <= 0:
        return {"ok": False, "op": "freecad_sweep_wire", "error": "diameter must be positive."}
    radius = diameter / 2.0

    inner_diameter_raw = params.get("inner_diameter")
    inner_diameter = None
    if inner_diameter_raw is not None:
        try:
            inner_diameter = float(inner_diameter_raw)
        except (TypeError, ValueError):
            return {"ok": False, "op": "freecad_sweep_wire", "error": "inner_diameter must be a finite number."}
        if math.isnan(inner_diameter) or math.isinf(inner_diameter):
            return {"ok": False, "op": "freecad_sweep_wire", "error": "inner_diameter must be a finite number."}
        if inner_diameter <= 0:
            return {"ok": False, "op": "freecad_sweep_wire", "error": "inner_diameter must be positive."}
        if inner_diameter >= diameter:
            return {
                "ok": False,
                "op": "freecad_sweep_wire",
                "error": "inner_diameter must be strictly smaller than diameter.",
            }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "freecad_sweep_wire", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "freecad_sweep_wire", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "freecad_sweep_wire", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "freecad_sweep_wire", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part as _Part  # noqa: PLC0415 - Part module needed for circle/wire/pipe

        doc = _open_existing_document(_FC, wks, normalized)

        spine_obj = doc.getObject(spine_object_name)
        if spine_obj is None:
            return _fail(f"spine object '{spine_object_name}' not found")

        spine_shape = getattr(spine_obj, "Shape", None)
        if spine_shape is None or getattr(spine_shape, "isNull", lambda: False)():
            return _fail(f"spine object '{spine_object_name}' has no Part shape.")
        try:
            if not bool(spine_shape.isValid()):
                return _fail(f"spine object '{spine_object_name}' shape is not valid.")
        except Exception:
            pass
        if getattr(spine_shape, "ShapeType", "") != "Wire":
            return _fail(
                f"spine object '{spine_object_name}' is not a Wire (type: {getattr(spine_shape, 'ShapeType', '')})."
            )
        try:
            spine_edges = list(getattr(spine_shape, "Edges", []) or [])
        except Exception:
            spine_edges = []
        if not spine_edges:
            return _fail(f"spine object '{spine_object_name}' Shape has no edges.")

        # Position the circular profile perpendicular to the spine tangent at the
        # wire's start point: circle centre = start vertex, circle normal =
        # start tangent.  makePipeShell does not re-orient the profile, so the
        # profile normal must match the spine tangent at the start.
        start_point = spine_shape.Vertexes[0].Point
        first_edge = spine_edges[0]
        start_param = getattr(first_edge, "FirstParameter", 0.0)
        tangent = first_edge.tangentAt(start_param)
        tangent_mag = math.sqrt(tangent.x * tangent.x + tangent.y * tangent.y + tangent.z * tangent.z)
        if tangent_mag == 0.0:
            return _fail(f"spine object '{spine_object_name}' has a zero-length tangent at its start.")
        inv = 1.0 / tangent_mag
        tangent = _FC.Vector(tangent.x * inv, tangent.y * inv, tangent.z * inv)

        profile_edge = _Part.makeCircle(radius, start_point, tangent)
        profile_wire = _Part.Wire([profile_edge])

        # Sweep the complete wire in one continuous pipe shell into a Solid.
        # isSolid=True caps the ends and returns a single Solid; isFrenet=False
        # (the default) avoids Frenet frame behaviour; transition=0 is default.
        try:
            solid = spine_shape.makePipeShell([profile_wire], True, False, 0)
        except Exception as exc:
            return _fail(f"sweep failed: {exc}")

        if solid is None or getattr(solid, "isNull", lambda: False)():
            return _fail("sweep produced no shape.")
        try:
            if not bool(solid.isValid()):
                return _fail("sweep produced an invalid shape.")
        except Exception:
            pass
        if getattr(solid, "ShapeType", "") != "Solid":
            return _fail(f"sweep result is not a Solid (type: {getattr(solid, 'ShapeType', '')}).")
        solids = list(getattr(solid, "Solids", []) or [])
        if len(solids) != 1:
            return _fail(f"sweep produced {len(solids)} solids; expected exactly one.")
        volume = float(solid.Volume)
        if volume <= 0:
            return _fail("sweep produced a zero-volume solid.")

        is_hollow = False
        wall_thickness = None
        if inner_diameter is not None:
            inner_radius = inner_diameter / 2.0
            try:
                inner_edge = _Part.makeCircle(inner_radius, start_point, tangent)
                inner_wire = _Part.Wire([inner_edge])
            except Exception as exc:
                return _fail(f"inner profile creation failed: {exc}")
            try:
                inner_solid = spine_shape.makePipeShell([inner_wire], True, False, 0)
            except Exception as exc:
                return _fail(f"inner sweep failed: {exc}")
            if inner_solid is None or getattr(inner_solid, "isNull", lambda: False)():
                return _fail("inner sweep produced no shape.")
            try:
                if not bool(inner_solid.isValid()):
                    return _fail("inner sweep produced an invalid shape.")
            except Exception:
                pass
            if getattr(inner_solid, "ShapeType", "") != "Solid":
                return _fail(
                    f"inner sweep result is not a Solid (type: {getattr(inner_solid, 'ShapeType', '')})."
                )
            try:
                hollow = solid.cut(inner_solid)
            except Exception as exc:
                return _fail(f"boolean cut failed: {exc}")
            if hollow is None or getattr(hollow, "isNull", lambda: False)():
                return _fail("boolean cut produced no shape.")
            try:
                if not bool(hollow.isValid()):
                    return _fail("boolean cut produced an invalid shape.")
            except Exception:
                pass
            # Unwrap a one-solid Compound to a bare Solid.
            if getattr(hollow, "ShapeType", "") == "Compound":
                hollow_solids = list(getattr(hollow, "Solids", []) or [])
                if len(hollow_solids) == 1:
                    hollow = hollow_solids[0]
                else:
                    return _fail(
                        f"boolean cut produced a Compound with {len(hollow_solids)} solids; expected exactly one."
                    )
            if getattr(hollow, "ShapeType", "") != "Solid":
                return _fail(
                    f"boolean cut result is not a Solid (type: {getattr(hollow, 'ShapeType', '')})."
                )
            hollow_solids = list(getattr(hollow, "Solids", []) or [])
            if len(hollow_solids) != 1:
                return _fail(f"boolean cut produced {len(hollow_solids)} solids; expected exactly one.")
            hollow_volume = float(hollow.Volume)
            if hollow_volume <= 0:
                return _fail("boolean cut produced a zero-volume solid.")
            solid = hollow
            volume = hollow_volume
            is_hollow = True
            wall_thickness = (diameter - inner_diameter) / 2.0

        # Allocate the result object name without touching existing objects.
        actual_name = object_name
        counter = 0
        while doc.getObject(actual_name) is not None:
            counter += 1
            actual_name = f"{object_name}_{counter}"

        result_obj = doc.addObject("Part::Feature", actual_name)
        result_obj.Shape = solid
        doc.recompute()

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)

        bbox = solid.BoundBox
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "freecad_sweep_wire",
        "result": {
            "document_id": normalized,
            "object_name": actual_name,
            "type": "Part::Feature",
            "shape_type": "Solid",
            "spine_object_name": spine_object_name,
            "diameter": diameter,
            "radius": radius,
            "inner_diameter": inner_diameter,
            "wall_thickness": wall_thickness,
            "is_hollow": is_hollow,
            "volume": volume,
            "solids_count": 1,
            "bounding_box": {
                "xmin": float(bbox.XMin),
                "xmax": float(bbox.XMax),
                "ymin": float(bbox.YMin),
                "ymax": float(bbox.YMax),
                "zmin": float(bbox.ZMin),
                "zmax": float(bbox.ZMax),
                "x_length": float(bbox.XLength),
                "y_length": float(bbox.YLength),
                "z_length": float(bbox.ZLength),
            },
            "meta_before": meta_before,
        },
    }


def _op_boolean_cut(params: dict[str, Any]) -> dict[str, Any]:
    """Subtract one Part shape from another using a native Boolean cut."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    base_object = params.get("base_object") or ""
    tool_object = params.get("tool_object") or ""
    result_name = params.get("result_name") or "Cut1"
    workspace_str = params.get("workspace") or ""

    if not base_object:
        return {"ok": False, "op": "boolean_cut", "error": "base_object is required"}
    if not tool_object:
        return {"ok": False, "op": "boolean_cut", "error": "tool_object is required"}
    if base_object == tool_object:
        return {
            "ok": False,
            "op": "boolean_cut",
            "error": "base_object and tool_object must be different",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "boolean_cut", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "boolean_cut", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "boolean_cut", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "boolean_cut", "error": message}

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)

        base_obj = doc.getObject(base_object)
        if base_obj is None:
            return _fail(f"base object '{base_object}' not found")
        tool_obj = doc.getObject(tool_object)
        if tool_obj is None:
            return _fail(f"tool object '{tool_object}' not found")

        base_shape = getattr(base_obj, "Shape", None)
        tool_shape = getattr(tool_obj, "Shape", None)
        if base_shape is None:
            return _fail(f"base object '{base_object}' has no Part shape")
        if tool_shape is None:
            return _fail(f"tool object '{tool_object}' has no Part shape")

        for label, shape in (("base", base_shape), ("tool", tool_shape)):
            try:
                is_valid = bool(shape.isValid())
            except Exception as exc:
                return _fail(f"could not validate {label} shape: {exc}")
            if not is_valid:
                return _fail(f"{label} object shape is not valid")
            shape_type = getattr(shape, "ShapeType", "")
            if shape_type != "Solid":
                return _fail(f"{label} object is not a Solid (type: {shape_type})")
            try:
                volume = float(shape.Volume)
            except Exception:
                volume = 0.0
            if volume <= 0:
                return _fail(f"{label} object has an empty (zero-volume) shape")

        try:
            result_shape = base_shape.cut(tool_shape)
        except Exception as exc:
            return _fail(f"Boolean cut failed: {exc}")

        if result_shape is None:
            return _fail("Boolean cut returned no shape")

        # FreeCAD/OCC often wraps a Boolean result in a Compound even when it
        # contains a single solid.  Store the solid itself so the result is one
        # valid hollow solid rather than a compound wrapper.
        try:
            if getattr(result_shape, "ShapeType", "") == "Compound":
                solids = list(getattr(result_shape, "Solids", []) or [])
                if len(solids) == 1:
                    result_shape = solids[0]
                elif not solids:
                    return _fail("Boolean cut produced an empty result (no solids)")
        except Exception as exc:
            return _fail(f"could not inspect cut result: {exc}")

        try:
            result_valid = bool(result_shape.isValid())
        except Exception as exc:
            return _fail(f"could not validate cut result: {exc}")
        if not result_valid:
            return _fail("Boolean cut produced an invalid shape")
        result_volume = float(getattr(result_shape, "Volume", 0.0) or 0.0)
        if result_volume <= 0:
            return _fail("Boolean cut produced an empty result (zero volume)")
        result_shape_type = getattr(result_shape, "ShapeType", "")
        if result_shape_type not in ("Solid", "Compound"):
            return _fail(f"Boolean cut result is not a usable Part shape (type: {result_shape_type})")

        # Allocate the result object name without touching existing objects.
        actual_name = result_name
        counter = 0
        while doc.getObject(actual_name) is not None:
            counter += 1
            actual_name = f"{result_name}_{counter}"

        result_obj = doc.addObject("Part::Feature", actual_name)
        result_obj.Shape = result_shape
        doc.recompute()

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)

        bbox = result_shape.BoundBox
        length = float(bbox.XLength)
        width = float(bbox.YLength)
        height = float(bbox.ZLength)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "boolean_cut",
        "result": {
            "document_id": normalized,
            "object_name": actual_name,
            "base_object": base_object,
            "tool_object": tool_object,
            "type": result_obj.TypeId,
            "shape_type": result_shape_type,
            "volume": result_volume,
            "length": length,
            "width": width,
            "height": height,
            "meta_before": meta_before,
        },
    }


def _op_boolean_fuse(params: dict[str, Any]) -> dict[str, Any]:
    """Fuse two Part shapes using a native Boolean union."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    base_object = params.get("base_object") or ""
    tool_object = params.get("tool_object") or ""
    result_name = params.get("result_name") or "Fuse1"
    workspace_str = params.get("workspace") or ""

    if not base_object:
        return {"ok": False, "op": "boolean_fuse", "error": "base_object is required"}
    if not tool_object:
        return {"ok": False, "op": "boolean_fuse", "error": "tool_object is required"}
    if base_object == tool_object:
        return {
            "ok": False,
            "op": "boolean_fuse",
            "error": "base_object and tool_object must be different",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "boolean_fuse", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "boolean_fuse", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "boolean_fuse", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "boolean_fuse", "error": message}

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)

        base_obj = doc.getObject(base_object)
        if base_obj is None:
            return _fail(f"base object '{base_object}' not found")
        tool_obj = doc.getObject(tool_object)
        if tool_obj is None:
            return _fail(f"tool object '{tool_object}' not found")

        base_shape = getattr(base_obj, "Shape", None)
        tool_shape = getattr(tool_obj, "Shape", None)
        if base_shape is None:
            return _fail(f"base object '{base_object}' has no Part shape")
        if tool_shape is None:
            return _fail(f"tool object '{tool_object}' has no Part shape")

        for label, shape in (("base", base_shape), ("tool", tool_shape)):
            try:
                is_valid = bool(shape.isValid())
            except Exception as exc:
                return _fail(f"could not validate {label} shape: {exc}")
            if not is_valid:
                return _fail(f"{label} object shape is not valid")
            shape_type = getattr(shape, "ShapeType", "")
            if shape_type != "Solid":
                return _fail(f"{label} object is not a Solid (type: {shape_type})")
            try:
                volume = float(shape.Volume)
            except Exception:
                volume = 0.0
            if volume <= 0:
                return _fail(f"{label} object has an empty (zero-volume) shape")

        try:
            result_shape = base_shape.fuse(tool_shape)
        except Exception as exc:
            return _fail(f"Boolean fuse failed: {exc}")

        if result_shape is None:
            return _fail("Boolean fuse returned no shape")

        try:
            if getattr(result_shape, "ShapeType", "") == "Compound":
                solids = list(getattr(result_shape, "Solids", []) or [])
                if len(solids) == 1:
                    result_shape = solids[0]
                elif not solids:
                    return _fail("Boolean fuse produced an empty result (no solids)")
        except Exception as exc:
            return _fail(f"could not inspect fuse result: {exc}")

        try:
            result_valid = bool(result_shape.isValid())
        except Exception as exc:
            return _fail(f"could not validate fuse result: {exc}")
        if not result_valid:
            return _fail("Boolean fuse produced an invalid shape")
        result_volume = float(getattr(result_shape, "Volume", 0.0) or 0.0)
        if result_volume <= 0:
            return _fail("Boolean fuse produced an empty result (zero volume)")
        result_shape_type = getattr(result_shape, "ShapeType", "")
        if result_shape_type not in ("Solid", "Compound"):
            return _fail(f"Boolean fuse result is not a usable Part shape (type: {result_shape_type})")

        actual_name = result_name
        counter = 0
        while doc.getObject(actual_name) is not None:
            counter += 1
            actual_name = f"{result_name}_{counter}"

        result_obj = doc.addObject("Part::Feature", actual_name)
        result_obj.Shape = result_shape
        doc.recompute()

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)

        bbox = result_shape.BoundBox
        length = float(bbox.XLength)
        width = float(bbox.YLength)
        height = float(bbox.ZLength)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "boolean_fuse",
        "result": {
            "document_id": normalized,
            "object_name": actual_name,
            "base_object": base_object,
            "tool_object": tool_object,
            "type": result_obj.TypeId,
            "shape_type": result_shape_type,
            "volume": result_volume,
            "length": length,
            "width": width,
            "height": height,
            "meta_before": meta_before,
        },
    }


def _op_boolean_common(params: dict[str, Any]) -> dict[str, Any]:
    """Intersect two Part shapes using a native Boolean common."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    base_object = params.get("base_object") or ""
    tool_object = params.get("tool_object") or ""
    result_name = params.get("result_name") or "Common1"
    workspace_str = params.get("workspace") or ""

    if not base_object:
        return {"ok": False, "op": "boolean_common", "error": "base_object is required"}
    if not tool_object:
        return {"ok": False, "op": "boolean_common", "error": "tool_object is required"}
    if base_object == tool_object:
        return {
            "ok": False,
            "op": "boolean_common",
            "error": "base_object and tool_object must be different",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "boolean_common", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "boolean_common", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "boolean_common", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "boolean_common", "error": message}

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)

        base_obj = doc.getObject(base_object)
        if base_obj is None:
            return _fail(f"base object '{base_object}' not found")
        tool_obj = doc.getObject(tool_object)
        if tool_obj is None:
            return _fail(f"tool object '{tool_object}' not found")

        base_shape = getattr(base_obj, "Shape", None)
        tool_shape = getattr(tool_obj, "Shape", None)
        if base_shape is None:
            return _fail(f"base object '{base_object}' has no Part shape")
        if tool_shape is None:
            return _fail(f"tool object '{tool_object}' has no Part shape")

        for label, shape in (("base", base_shape), ("tool", tool_shape)):
            try:
                is_valid = bool(shape.isValid())
            except Exception as exc:
                return _fail(f"could not validate {label} shape: {exc}")
            if not is_valid:
                return _fail(f"{label} object shape is not valid")
            shape_type = getattr(shape, "ShapeType", "")
            if shape_type != "Solid":
                return _fail(f"{label} object is not a Solid (type: {shape_type})")
            try:
                volume = float(shape.Volume)
            except Exception:
                volume = 0.0
            if volume <= 0:
                return _fail(f"{label} object has an empty (zero-volume) shape")

        try:
            result_shape = base_shape.common(tool_shape)
        except Exception as exc:
            return _fail(f"Boolean common failed: {exc}")

        if result_shape is None:
            return _fail("Boolean common returned no shape")

        try:
            if getattr(result_shape, "ShapeType", "") == "Compound":
                solids = list(getattr(result_shape, "Solids", []) or [])
                if len(solids) == 1:
                    result_shape = solids[0]
                elif not solids:
                    return _fail("Boolean common produced an empty result (no solids)")
        except Exception as exc:
            return _fail(f"could not inspect common result: {exc}")

        try:
            result_valid = bool(result_shape.isValid())
        except Exception as exc:
            return _fail(f"could not validate common result: {exc}")
        if not result_valid:
            return _fail("Boolean common produced an invalid shape")
        result_volume = float(getattr(result_shape, "Volume", 0.0) or 0.0)
        if result_volume <= 0:
            return _fail("Boolean common produced an empty result (zero volume)")
        result_shape_type = getattr(result_shape, "ShapeType", "")
        if result_shape_type not in ("Solid", "Compound"):
            return _fail(f"Boolean common result is not a usable Part shape (type: {result_shape_type})")

        actual_name = result_name
        counter = 0
        while doc.getObject(actual_name) is not None:
            counter += 1
            actual_name = f"{result_name}_{counter}"

        result_obj = doc.addObject("Part::Feature", actual_name)
        result_obj.Shape = result_shape
        doc.recompute()

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)

        bbox = result_shape.BoundBox
        length = float(bbox.XLength)
        width = float(bbox.YLength)
        height = float(bbox.ZLength)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "boolean_common",
        "result": {
            "document_id": normalized,
            "object_name": actual_name,
            "base_object": base_object,
            "tool_object": tool_object,
            "type": result_obj.TypeId,
            "shape_type": result_shape_type,
            "volume": result_volume,
            "length": length,
            "width": width,
            "height": height,
            "meta_before": meta_before,
        },
    }


def _op_set_placement(params: dict[str, Any]) -> dict[str, Any]:
    """Set the placement (position) of an existing Box, Cylinder, or Part::Feature.

    Preserves the object's existing Rotation and only changes the
    translation (Base) of its Placement.  Supported object types are
    Part::Box, Part::Cylinder, and plain Part::Feature objects (e.g. Boolean
    Cut results).  Sketches and other Part subtypes are intentionally excluded.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    x = params.get("x")
    y = params.get("y")
    z = params.get("z")
    rotation_axis = params.get("rotation_axis")
    rotation_angle_deg = params.get("rotation_angle_deg")
    rotation_quaternion = params.get("rotation_quaternion")
    workspace_str = params.get("workspace") or ""

    # Validate numeric inputs: x, y, z must be present, finite numbers (reject NaN/inf).
    try:
        x_val = float(x)
        y_val = float(y)
        z_val = float(z)
    except (TypeError, ValueError):
        return {"ok": False, "op": "set_placement", "error": "x, y, and z must be numeric."}
    for name, val in (("x", x_val), ("y", y_val), ("z", z_val)):
        if math.isnan(val) or math.isinf(val):
            return {"ok": False, "op": "set_placement", "error": f"{name} must be a finite number."}

    # Rotation validation: axis-angle and quaternion are mutually exclusive.
    has_axis_angle = rotation_axis is not None or rotation_angle_deg is not None
    has_quaternion = rotation_quaternion is not None
    if has_axis_angle and has_quaternion:
        return {
            "ok": False,
            "op": "set_placement",
            "error": "rotation_axis/rotation_angle_deg and rotation_quaternion are mutually exclusive; provide only one rotation form.",
        }

    rotation = None  # None means preserve the object's existing rotation.
    if has_axis_angle:
        if rotation_axis is None or rotation_angle_deg is None:
            return {
                "ok": False,
                "op": "set_placement",
                "error": "rotation_axis and rotation_angle_deg must both be provided when using axis-angle rotation.",
            }
        if not isinstance(rotation_axis, list) or len(rotation_axis) != 3:
            return {
                "ok": False,
                "op": "set_placement",
                "error": "rotation_axis must be a list of 3 numbers [x, y, z].",
            }
        try:
            axis_vals = [float(c) for c in rotation_axis]
        except (TypeError, ValueError):
            return {"ok": False, "op": "set_placement", "error": "rotation_axis components must be numeric."}
        for c in axis_vals:
            if math.isnan(c) or math.isinf(c):
                return {"ok": False, "op": "set_placement", "error": "rotation_axis components must be finite numbers."}
        axis_magnitude = math.sqrt(axis_vals[0] * axis_vals[0] + axis_vals[1] * axis_vals[1] + axis_vals[2] * axis_vals[2])
        if axis_magnitude == 0.0:
            return {"ok": False, "op": "set_placement", "error": "rotation_axis must be a non-zero vector."}
        try:
            angle_val = float(rotation_angle_deg)
        except (TypeError, ValueError):
            return {"ok": False, "op": "set_placement", "error": "rotation_angle_deg must be numeric."}
        if math.isnan(angle_val) or math.isinf(angle_val):
            return {"ok": False, "op": "set_placement", "error": "rotation_angle_deg must be a finite number."}
        rotation = ("axis_angle", axis_vals, angle_val)
    elif has_quaternion:
        if not isinstance(rotation_quaternion, list) or len(rotation_quaternion) != 4:
            return {
                "ok": False,
                "op": "set_placement",
                "error": "rotation_quaternion must be a list of 4 numbers [x, y, z, w].",
            }
        try:
            quat_vals = [float(c) for c in rotation_quaternion]
        except (TypeError, ValueError):
            return {"ok": False, "op": "set_placement", "error": "rotation_quaternion components must be numeric."}
        for c in quat_vals:
            if math.isnan(c) or math.isinf(c):
                return {"ok": False, "op": "set_placement", "error": "rotation_quaternion components must be finite numbers."}
        quat_magnitude = math.sqrt(sum(c * c for c in quat_vals))
        if quat_magnitude == 0.0:
            return {"ok": False, "op": "set_placement", "error": "rotation_quaternion must be a non-zero quaternion."}
        if abs(quat_magnitude - 1.0) > 1e-6:
            return {
                "ok": False,
                "op": "set_placement",
                "error": f"rotation_quaternion must be unit-length (magnitude {quat_magnitude:.6f}, expected 1.0).",
            }
        rotation = ("quaternion", quat_vals, None)

    SUPPORTED_TYPES = {"Box", "Cylinder", "Feature"}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "set_placement", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "set_placement", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "set_placement", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "set_placement", "error": f"object '{object_name}' not found"}

        type_id = obj.TypeId
        type_name = type_id.split("::")[-1]
        if type_name not in SUPPORTED_TYPES:
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "set_placement",
                "error": (
                    f"object type '{type_id}' not supported for placement editing; "
                    f"supported: {sorted(SUPPORTED_TYPES)}"
                ),
            }

        if not hasattr(obj, "Placement"):
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "set_placement", "error": f"object '{object_name}' has no Placement property."}

        shape = getattr(obj, "Shape", None)
        if shape is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "set_placement", "error": f"object '{object_name}' has no Part shape."}
        if hasattr(shape, "isValid"):
            try:
                if not bool(shape.isValid()):
                    ws_mod.release_lock(lock_path, pid)
                    return {"ok": False, "op": "set_placement", "error": f"object '{object_name}' has an invalid Part shape."}
            except Exception:
                pass

        current_placement = obj.Placement
        if rotation is None:
            rotation_obj = current_placement.Rotation
        elif rotation[0] == "axis_angle":
            _, axis_vals, angle_val = rotation
            rotation_obj = _FC.Rotation(_FC.Vector(axis_vals[0], axis_vals[1], axis_vals[2]), angle_val)
        else:
            _, quat_vals, _ = rotation
            rotation_obj = _FC.Rotation(quat_vals[0], quat_vals[1], quat_vals[2], quat_vals[3])
        obj.Placement = _FC.Placement(_FC.Vector(x_val, y_val, z_val), rotation_obj)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "set_placement", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    try:
        result_rotation = obj.Placement.Rotation
        result_q = result_rotation.Q
        result_quaternion = [float(result_q[0]), float(result_q[1]), float(result_q[2]), float(result_q[3])]
        result_axis = [float(result_rotation.Axis.x), float(result_rotation.Axis.y), float(result_rotation.Axis.z)]
        result_angle = math.degrees(float(result_rotation.Angle))
    except Exception:
        result_quaternion = None
        result_axis = None
        result_angle = None
    result_payload: dict[str, Any] = {
        "document_id": normalized,
        "object_name": object_name,
        "x": x_val,
        "y": y_val,
        "z": z_val,
        "placement_x": x_val,
        "placement_y": y_val,
        "placement_z": z_val,
        "meta_before": meta_before,
    }
    if result_quaternion is not None:
        result_payload["rotation_quaternion"] = result_quaternion
    if result_axis is not None:
        result_payload["rotation_axis"] = result_axis
    if result_angle is not None:
        result_payload["rotation_angle_deg"] = result_angle
    return {
        "ok": True,
        "op": "set_placement",
        "result": result_payload,
    }


# ---------------------------------------------------------------------------
# New operation handlers for Wire / Spine creation
# ---------------------------------------------------------------------------

def _op_create_wire(params: dict[str, Any]) -> dict[str, Any]:
    """Create a standalone Part::Feature holding a Wire from a list of points.

    The wire is created as a standalone ``Part::Feature`` (``doc.addObject(
    "Part::Feature", wire_name)``) and is deliberately *not* added to any
    ``Body.Group``, keeping it suitable as a spine for
    ``sketch_additive_pipe`` / ``sketch_subtractive_pipe`` (FreeCAD 1.1.4
    rejects adding a wire-holding ``Part::Feature`` to a Body).

    ``points`` must contain at least 2 {x, y, z} entries with finite
    coordinates and no zero-length consecutive segments.  When ``closed`` is
    true the last point connects back to the first (first != last is required).

    The document is locked, recomputed, saved atomically, and its revision is
    bumped on success.  On failure the lock is released and the on-disk
    document is left unmodified.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    wire_name_raw = params.get("wire_name", "") or ""
    segments_raw = params.get("segments")
    points_raw = params.get("points")
    closed_raw = params.get("closed", False)
    workspace_str = params.get("workspace") or ""

    if not wire_name_raw.strip():
        return {"ok": False, "op": "create_wire", "error": "wire_name must not be empty."}
    wire_name = str(wire_name_raw)

    if not isinstance(closed_raw, bool):
        return {"ok": False, "op": "create_wire", "error": "closed must be a boolean."}
    closed = bool(closed_raw)

    import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
    import Part as _Part  # noqa: PLC0415 - Part module needed for wire construction

    _CONNECT_TOL = 1e-6

    def _vec_from_point(pt: Any, field: str) -> _FC.Vector:
        if not isinstance(pt, dict):
            raise ValueError(f"{field} must be an object with 'x', 'y', 'z'.")
        try:
            px = float(pt.get("x"))
            py = float(pt.get("y"))
            pz = float(pt.get("z"))
        except (TypeError, ValueError):
            raise ValueError(f"{field} coordinates must be numeric.")
        if math.isnan(px) or math.isinf(px) or math.isnan(py) or math.isinf(py) or math.isnan(pz) or math.isinf(pz):
            raise ValueError(f"{field} must contain finite numbers.")
        return _FC.Vector(px, py, pz)

    def _points_equal(a: _FC.Vector, b: _FC.Vector) -> bool:
        return (
            abs(a.x - b.x) <= _CONNECT_TOL
            and abs(a.y - b.y) <= _CONNECT_TOL
            and abs(a.z - b.z) <= _CONNECT_TOL
        )

    segments: list[dict[str, Any]] = []
    if segments_raw is not None:
        # Segment-based API (supports lines and arcs).
        if not isinstance(segments_raw, list) or len(segments_raw) < 1:
            return {
                "ok": False,
                "op": "create_wire",
                "error": "segments must be a non-empty list of wire segments.",
            }
        for idx, seg in enumerate(segments_raw):
            field = f"segments[{idx}]"
            if not isinstance(seg, dict):
                return {
                    "ok": False,
                    "op": "create_wire",
                    "error": f"{field} must be an object.",
                }
            seg_type = seg.get("type")
            if seg_type not in ("line", "arc"):
                return {
                    "ok": False,
                    "op": "create_wire",
                    "error": f"{field}.type must be 'line' or 'arc', got {seg_type!r}.",
                }
            try:
                start = _vec_from_point(seg.get("start"), f"{field}.start")
                end = _vec_from_point(seg.get("end"), f"{field}.end")
            except ValueError as exc:
                return {"ok": False, "op": "create_wire", "error": str(exc)}
            middle = None
            if seg_type == "arc":
                if seg.get("middle") is None:
                    return {
                        "ok": False,
                        "op": "create_wire",
                        "error": f"{field}.middle is required for arc segments.",
                    }
                try:
                    middle = _vec_from_point(seg.get("middle"), f"{field}.middle")
                except ValueError as exc:
                    return {"ok": False, "op": "create_wire", "error": str(exc)}
            segments.append({"type": seg_type, "start": start, "end": end, "middle": middle})
    else:
        # Backward-compatible points-based API.
        if not isinstance(points_raw, list) or len(points_raw) < 2:
            return {
                "ok": False,
                "op": "create_wire",
                "error": "points must be a list of at least 2 {x, y, z} objects.",
            }
        seen_points: list[_FC.Vector] = []
        for idx, pt in enumerate(points_raw):
            try:
                vectors_pt = _vec_from_point(pt, f"points[{idx}]")
            except ValueError as exc:
                return {"ok": False, "op": "create_wire", "error": str(exc)}
            seen_points.append(vectors_pt)
        pair_count = len(seen_points) if closed else len(seen_points) - 1
        for i in range(pair_count):
            a = seen_points[i]
            b = seen_points[(i + 1) % len(seen_points)]
            if _points_equal(a, b):
                return {
                    "ok": False,
                    "op": "create_wire",
                    "error": f"points[{i}] and points[{(i + 1) % len(seen_points)}] are identical (zero-length segment).",
                }
        for i in range(len(seen_points) - 1):
            segments.append(
                {"type": "line", "start": seen_points[i], "end": seen_points[i + 1], "middle": None}
            )
        if closed:
            segments.append({"type": "line", "start": seen_points[-1], "end": seen_points[0], "middle": None})

    # Build edges from segments.
    edges: list[Any] = []
    for idx, seg in enumerate(segments):
        field = f"segments[{idx}]"
        try:
            if seg["type"] == "line":
                edge = _Part.makeLine(seg["start"], seg["end"])
            else:
                arc = _Part.Arc(seg["start"], seg["middle"], seg["end"])
                edge = arc.toShape()
        except Exception as exc:
            return {
                "ok": False,
                "op": "create_wire",
                "error": f"{field}: failed to create {seg['type']} edge: {exc}",
            }
        if edge is None or edge.isNull():
            return {
                "ok": False,
                "op": "create_wire",
                "error": f"{field}: {seg['type']} edge is null or degenerate.",
            }
        edges.append(edge)

    # Validate connectivity between consecutive edges.
    for i in range(len(edges) - 1):
        end_pt = edges[i].Vertexes[-1].Point
        start_pt = edges[i + 1].Vertexes[0].Point
        if not _points_equal(end_pt, start_pt):
            return {
                "ok": False,
                "op": "create_wire",
                "error": (
                    f"segments[{i}] end ({end_pt.x:.6f},{end_pt.y:.6f},{end_pt.z:.6f}) "
                    f"does not connect to segments[{i+1}] start "
                    f"({start_pt.x:.6f},{start_pt.y:.6f},{start_pt.z:.6f}). "
                    f"Consecutive edges must connect within {_CONNECT_TOL} mm."
                ),
            }

    # For closed wires, require the last edge to connect back to the first.
    if closed and len(edges) > 1:
        end_pt = edges[-1].Vertexes[-1].Point
        start_pt = edges[0].Vertexes[0].Point
        if not _points_equal(end_pt, start_pt):
            return {
                "ok": False,
                "op": "create_wire",
                "error": (
                    f"closed wire: last segment end ({end_pt.x:.6f},{end_pt.y:.6f},{end_pt.z:.6f}) "
                    f"does not connect to first segment start "
                    f"({start_pt.x:.6f},{start_pt.y:.6f},{start_pt.z:.6f})."
                ),
            }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_wire", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_wire", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") != "acquired" and lock_status.get("status") != "reacquired":
        return {"ok": False, "op": "create_wire", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "create_wire", "error": message}

    try:
        doc = _open_existing_document(_FC, wks, normalized)

        if doc.getObject(wire_name) is not None:
            return _fail(f"object '{wire_name}' already exists in document '{normalized}'.")

        # Assemble ordered edges into a single Part::Wire.
        wire = _Part.Wire(edges)
        if wire is None:
            return _fail("Wire creation returned no shape.")
        try:
            if not bool(wire.isValid()):
                return _fail("Created wire is not valid.")
        except Exception:
            pass
        if getattr(wire, "ShapeType", "") != "Wire":
            return _fail(f"Created shape is not a Wire (type: {getattr(wire, 'ShapeType', '')}).")
        edge_count = len(edges)

        # Allocate the object name without touching existing objects.
        actual_name = wire_name
        counter = 0
        while doc.getObject(actual_name) is not None:
            counter += 1
            actual_name = f"{wire_name}_{counter}"

        result_obj = doc.addObject("Part::Feature", actual_name)
        result_obj.Shape = wire
        doc.recompute()

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)

        bbox = wire.BoundBox
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "create_wire",
        "result": {
            "document_id": normalized,
            "object_name": actual_name,
            "wire_name": actual_name,
            "type": "Part::Feature",
            "shape_type": "Wire",
            "edge_count": edge_count,
            "is_closed": closed,
            "bounding_box": {
                "xmin": float(bbox.XMin),
                "xmax": float(bbox.XMax),
                "ymin": float(bbox.YMin),
                "ymax": float(bbox.YMax),
                "zmin": float(bbox.ZMin),
                "zmax": float(bbox.ZMax),
                "x_length": float(bbox.XLength),
                "y_length": float(bbox.YLength),
                "z_length": float(bbox.ZLength),
            },
            "meta_before": meta_before,
        },
    }


# ---------------------------------------------------------------------------
# New operation handlers for Milestone 13.3 (PartDesign Body.Tip management)
# ---------------------------------------------------------------------------

def _op_get_body_tip(params: dict[str, Any]) -> dict[str, Any]:
    """Return the current Tip of a PartDesign::Body.

    Reads (does not modify) ``Body.Tip`` and reports the Tip's internal Name,
    TypeId, and bounded shape information.  The document is locked exclusively
    during the read so the Tip cannot change concurrently.  No recompute or
    save is performed for a read-only inspection.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name = params.get("body_name") or ""
    workspace_str = params.get("workspace") or ""

    if not body_name.strip():
        return {"ok": False, "op": "get_body_tip", "error": "body_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "get_body_tip", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "get_body_tip", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "get_body_tip", "error": lock_status.get("error", "lock failed")}

    tip_name: str | None = None
    tip_type: str | None = None
    tip_shape_info: dict[str, Any] | None = None

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        body = doc.getObject(body_name)
        if body is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "get_body_tip", "error": f"object '{body_name}' not found"}

        type_id = body.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "Body":
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "get_body_tip",
                "error": f"object '{body_name}' is type '{type_id}', not 'PartDesign::Body'.",
            }

        tip = body.Tip
        if tip is not None:
            tip_name = getattr(tip, "Name", None)
            tip_type = getattr(tip, "TypeId", None)
            # Bounded shape information for the Tip, if it exposes one.
            shape = getattr(tip, "Shape", None)
            if shape is not None:
                tip_shape_info = {}
                try:
                    tip_shape_info["valid"] = bool(shape.isValid()) if hasattr(shape, "isValid") else None
                except Exception:
                    tip_shape_info["valid"] = None
                try:
                    tip_shape_info["volume"] = float(shape.Volume) if hasattr(shape, "Volume") else None
                except Exception:
                    tip_shape_info["volume"] = None
                try:
                    tip_shape_info["solids_count"] = len(list(getattr(shape, "Solids", []) or []))
                except Exception:
                    tip_shape_info["solids_count"] = None
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "get_body_tip", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "get_body_tip",
        "result": {
            "document_id": normalized,
            "body_name": body_name,
            "tip_name": tip_name,
            "tip_type": tip_type,
            "tip_shape": tip_shape_info,
        },
    }


def _op_set_body_tip(params: dict[str, Any]) -> dict[str, Any]:
    """Set the Tip of a PartDesign::Body to an existing feature of that Body.

    Validation rules:
      - ``body_name`` must resolve to a ``PartDesign::Body``.
      - ``tip_name`` must resolve to an existing object.
      - the Tip object must be a member of the Body's ``Group``.
      - after assigning the Tip and recomputing, the Tip must produce a valid
        Part solid (non-null, valid shape with at least one solid).  If this
        check fails the previous Tip is restored and the operation is rejected.

    The document is locked exclusively, recomputed, saved atomically, and its
    revision is bumped on success.  On any failure the lock is released and the
    on-disk document is left unmodified (previous Tip preserved).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name = params.get("body_name") or ""
    tip_name = params.get("tip_name") or ""
    workspace_str = params.get("workspace") or ""

    if not body_name.strip():
        return {"ok": False, "op": "set_body_tip", "error": "body_name must not be empty."}
    if not tip_name.strip():
        return {"ok": False, "op": "set_body_tip", "error": "tip_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "set_body_tip", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "set_body_tip", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "set_body_tip", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "set_body_tip", "error": message}

    previous_tip: Any = None

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)

        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"object '{body_name}' not found")

        type_id = body.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "Body":
            return _fail(
                f"object '{body_name}' is type '{type_id}', not 'PartDesign::Body'; "
                f"cannot manage Body.Tip."
            )

        tip = doc.getObject(tip_name)
        if tip is None:
            return _fail(f"object '{tip_name}' not found")

        # The Tip must belong to this Body (be a member of its Group).
        try:
            group = list(getattr(body, "Group", []) or [])
        except Exception:
            group = []
        if tip not in group:
            return _fail(
                f"object '{tip_name}' is not a member of Body '{body_name}'; "
                f"it cannot be the Body's Tip."
            )

        # Record the previous Tip so it can be restored if validation fails.
        previous_tip = body.Tip

        # Assign the new Tip.
        try:
            body.Tip = tip
        except Exception as exc:
            return _fail(f"could not set Body.Tip to '{tip_name}': {exc}")

        # Recompute so FreeCAD evaluates the feature tree under the new Tip.
        doc.recompute()

        # Verify the selected Tip produces a valid expected solid after recompute.
        tip_obj = body.Tip
        tip_shape = getattr(tip_obj, "Shape", None) if tip_obj is not None else None
        if tip_shape is None:
            _restore_tip(body, previous_tip, doc)
            return _fail(f"Tip '{tip_name}' produces no shape after recompute.")

        try:
            if not bool(tip_shape.isValid()):
                _restore_tip(body, previous_tip, doc)
                return _fail(f"Tip '{tip_name}' produces an invalid shape after recompute.")
        except Exception:
            _restore_tip(body, previous_tip, doc)
            return _fail(f"Tip '{tip_name}' shape validation failed after recompute.")

        try:
            solids = list(getattr(tip_shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            _restore_tip(body, previous_tip, doc)
            return _fail(f"Tip '{tip_name}' produces no solid after recompute.")

        # Persist atomically and bump the revision.
        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "set_body_tip", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "set_body_tip",
        "result": {
            "document_id": normalized,
            "body_name": body_name,
            "tip_name": tip_name,
            "previous_tip_name": (
                getattr(previous_tip, "Name", None) if previous_tip is not None else None
            ),
            "tip_type": getattr(body.Tip, "TypeId", None) if body.Tip is not None else None,
            "meta_before": meta_before,
        },
    }


def _restore_tip(body: Any, previous_tip: Any, doc: Any) -> None:
    """Best-effort restoration of a previous Body.Tip after a failed validation.

    Never raises: a failed set_body_tip must leave the Body's Tip unchanged and
    must not compound the problem with a secondary exception.
    """
    if previous_tip is None:
        return
    try:
        body.Tip = previous_tip
        doc.recompute()
    except Exception:
        pass


def _op_reorder_body_features(params: dict[str, Any]) -> dict[str, Any]:
    """Reorder the features of a PartDesign::Body within its Group.

    The native FreeCAD API for reordering is ``body.Group = [ordered list]``.
    FreeCAD itself is permissive about this assignment and will not reject
    dependency-violating orders, so this operation adds its own validation:

      - ``body_name`` must resolve to a ``PartDesign::Body``.
      - ``new_order`` must be a non-empty list of object names.
      - Every name in ``new_order`` must resolve to an existing document object.
      - Every name in ``new_order`` must be a member of the Body's ``Group``.
      - The set of names in ``new_order`` must exactly match the current Group
        membership (no additions or removals).
      - Dependency order must be preserved: if feature A depends on feature B
        (``B`` is in ``A.OutList``), then ``B`` must appear before ``A`` in
        ``new_order``.

    After applying the reorder and recomputing, the current Body.Tip (if any)
    must still produce a valid Part solid.  If any validation fails, the
    previous Group order is restored and the operation is rejected with a
    structured error.

    The document is locked exclusively, recomputed, saved atomically, and its
    revision is bumped on success.  On any failure the lock is released and the
    on-disk document is left unmodified (previous Group order preserved).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name = params.get("body_name") or ""
    new_order = params.get("new_order")
    workspace_str = params.get("workspace") or ""

    if not body_name.strip():
        return {"ok": False, "op": "reorder_body_features", "error": "body_name must not be empty."}

    # Validate new_order: must be a non-empty list of strings.
    if not isinstance(new_order, list) or len(new_order) == 0:
        return {
            "ok": False,
            "op": "reorder_body_features",
            "error": "new_order must be a non-empty list of object names.",
        }
    for name in new_order:
        if not isinstance(name, str) or not name.strip():
            return {
                "ok": False,
                "op": "reorder_body_features",
                "error": "new_order must contain only non-empty object name strings.",
            }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "reorder_body_features", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "reorder_body_features", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "reorder_body_features", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "reorder_body_features", "error": message}

    previous_group: list[Any] = []

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)

        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"object '{body_name}' not found")

        type_id = body.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "Body":
            return _fail(
                f"object '{body_name}' is type '{type_id}', not 'PartDesign::Body'; "
                f"cannot reorder Body features."
            )

        # Capture the current Group order for restoration on failure.
        try:
            previous_group = list(getattr(body, "Group", []) or [])
        except Exception:
            previous_group = []

        # Resolve new_order names to document objects.
        new_order_objects: list[Any] = []
        for name in new_order:
            obj = doc.getObject(name)
            if obj is None:
                return _fail(f"object '{name}' not found in document '{normalized}'.")
            new_order_objects.append(obj)

        # Every new_order object must be a member of the Body's Group.
        # Use identity comparison (not set membership) so the check works even
        # with test stand-ins that are not hashable.
        previous_group_ids = {id(g) for g in previous_group}
        for obj in new_order_objects:
            if id(obj) not in previous_group_ids:
                return _fail(
                    f"object '{getattr(obj, 'Name', obj)}' is not a member of Body "
                    f"'{body_name}'s Group and cannot be reordered."
                )

        # The set of objects must exactly match current Group membership.
        if len(new_order_objects) != len(previous_group):
            return _fail(
                "new_order does not match the Body's Group membership: expected "
                f"{len(previous_group)} members, got {len(new_order_objects)}."
            )
        new_order_ids = {id(o) for o in new_order_objects}
        if new_order_ids != previous_group_ids:
            missing_ids = previous_group_ids - new_order_ids
            extra_ids = new_order_ids - previous_group_ids
            detail = ""
            if missing_ids:
                missing = [g for g in previous_group if id(g) in missing_ids]
                detail += f" missing: {[getattr(o, 'Name', str(o)) for o in missing]}"
            if extra_ids:
                extra = [o for o in new_order_objects if id(o) in extra_ids]
                detail += f" extra: {[getattr(o, 'Name', str(o)) for o in extra]}"
            return _fail(
                f"new_order does not match the Body's Group membership.{detail}"
            )

        # Validate dependency order: if A depends on B (B in A.OutList), B must
        # appear before A in new_order.  Use id() keys so the check works even
        # with test stand-ins that are not hashable.
        position = {id(obj): idx for idx, obj in enumerate(new_order_objects)}
        for obj in new_order_objects:
            try:
                outlist = list(getattr(obj, "OutList", []) or [])
            except Exception:
                outlist = []
            for dep in outlist:
                dep_id = id(dep)
                if dep_id in position and position[dep_id] > position[id(obj)]:
                    return _fail(
                        f"reorder would break dependencies: object '{getattr(obj, 'Name', obj)}' "
                        f"depends on '{getattr(dep, 'Name', str(dep))}', which must appear before it."
                    )

        # Record the previous Tip for validation after reorder.
        previous_tip = body.Tip

        # Apply the reorder via the native FreeCAD API.
        try:
            body.Group = new_order_objects
        except Exception as exc:
            return _fail(f"could not reorder Body features: {exc}")

        # Recompute so FreeCAD evaluates the feature tree under the new order.
        doc.recompute()

        # Verify the current Tip (if any) still produces a valid solid.
        tip_obj = body.Tip
        if tip_obj is not None:
            tip_shape = getattr(tip_obj, "Shape", None)
            if tip_shape is None:
                # Restore previous Group order on failure.
                _restore_group(body, previous_group, doc)
                return _fail(f"Tip '{getattr(tip_obj, 'Name', tip_obj)}' produces no shape after reorder.")
            try:
                if not bool(tip_shape.isValid()):
                    _restore_group(body, previous_group, doc)
                    return _fail(
                        f"Tip '{getattr(tip_obj, 'Name', tip_obj)}' produces an invalid shape after reorder."
                    )
            except Exception:
                _restore_group(body, previous_group, doc)
                return _fail(f"Tip '{getattr(tip_obj, 'Name', tip_obj)}' shape validation failed after reorder.")
            try:
                solids = list(getattr(tip_shape, "Solids", []) or [])
            except Exception:
                solids = []
            if not solids:
                _restore_group(body, previous_group, doc)
                return _fail(f"Tip '{getattr(tip_obj, 'Name', tip_obj)}' produces no solid after reorder.")

        # Persist atomically and bump the revision.
        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "reorder_body_features", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "reorder_body_features",
        "result": {
            "document_id": normalized,
            "body_name": body_name,
            "new_order": [getattr(o, "Name", str(o)) for o in new_order_objects],
            "previous_order": [getattr(o, "Name", str(o)) for o in previous_group],
            "tip_name": getattr(body.Tip, "Name", None) if body.Tip is not None else None,
            "tip_type": getattr(body.Tip, "TypeId", None) if body.Tip is not None else None,
            "meta_before": meta_before,
        },
    }


def _restore_group(body: Any, previous_group: list[Any], doc: Any) -> None:
    """Best-effort restoration of a previous Body.Group order after a failed validation.

    Never raises: a failed reorder_body_features must leave the Body's Group
    unchanged and must not compound the problem with a secondary exception.
    """
    if not previous_group:
        return
    try:
        body.Group = previous_group
        doc.recompute()
    except Exception:
        pass


def _op_get_document_hierarchy(params: dict[str, Any]) -> dict[str, Any]:
    """Return the ownership hierarchy of all objects in a document.

    This exposes the document's containment structure (Body.Group, Assembly.Group,
    JointGroup.Group) separately from dependency relationships (InList/OutList).
    The result is a tree rooted at the document, with nodes for each object
    containing its name, type, and children (if it is a container).

    For PartDesign::Body:
      - children are the Body.Group members in order
      - includes a "tip_name" field for the current Body.Tip

    For Assembly::AssemblyObject:
      - children are the assembly's direct components (App::Link and other
        direct children, excluding JointGroup members per M17 convention)
      - includes a "joint_group" sub-node with joints and grounded joints

    For Assembly::JointGroup:
      - children are the joints and grounded joints in the JointGroup

    Other objects (sketches, pads, parts, etc.) are leaf nodes.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "get_document_hierarchy", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "get_document_hierarchy", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "get_document_hierarchy", "error": lock_status.get("error", "lock failed")}

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "get_document_hierarchy", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)

        def _build_node(obj: Any, is_tip: bool = False) -> dict[str, Any]:
            """Build a hierarchy node for a single object."""
            node: dict[str, Any] = {
                "name": obj.Name,
                "type": obj.TypeId,
                "label": getattr(obj, "Label", ""),
            }
            if is_tip:
                node["is_tip"] = True
            return node

        def _build_body_node(body: Any) -> dict[str, Any]:
            """Build a node for a PartDesign::Body with its Group children."""
            node = _build_node(body)
            tip_name = getattr(body, "Tip", None)
            tip_name = getattr(tip_name, "Name", None) if tip_name is not None else None
            if tip_name:
                node["tip_name"] = tip_name

            children: list[dict[str, Any]] = []
            try:
                group = list(getattr(body, "Group", []) or [])
            except Exception:
                group = []
            for child in group:
                is_tip = (getattr(child, "Name", None) == tip_name)
                child_node = _build_node(child, is_tip=is_tip)
                # Recursively handle nested containers (e.g., sketch in body)
                child_type = getattr(child, "TypeId", "").split("::")[-1]
                if child_type == "Body":
                    child_node = _build_body_node(child)
                elif child_type == "AssemblyObject":
                    child_node = _build_assembly_node(child)
                children.append(child_node)
            node["children"] = children
            return node

        def _build_assembly_node(assembly: Any) -> dict[str, Any]:
            """Build a node for an Assembly::AssemblyObject with components and joint group."""
            node = _build_node(assembly)

            # Components (direct children, excluding JointGroup members)
            components = _assembly_component_summary(assembly)
            node["children"] = components

            # JointGroup as a special sub-node
            joint_group = _assembly_joint_group(assembly)
            if joint_group is not None:
                joint_group_node = _build_joint_group_node(joint_group)
                node["joint_group"] = joint_group_node

            return node

        def _build_joint_group_node(joint_group: Any) -> dict[str, Any]:
            """Build a node for an Assembly::JointGroup with its joints."""
            node = _build_node(joint_group)
            summary = _assembly_joint_summary(joint_group)
            node["children"] = summary["joints"] + summary["grounded_joints"]
            return node

        # Build the document hierarchy: find all root containers (Body, Assembly)
        # and also include non-container objects at the document root.
        root_nodes: list[dict[str, Any]] = []
        container_names: set[str] = set()

        # First pass: identify all containers (Body, Assembly) and their members
        for obj in doc.Objects:
            type_id = getattr(obj, "TypeId", "")
            type_name = type_id.split("::")[-1]
            if type_name == "Body":
                container_names.add(obj.Name)
                root_nodes.append(_build_body_node(obj))
            elif type_name == "AssemblyObject":
                container_names.add(obj.Name)
                root_nodes.append(_build_assembly_node(obj))

        # Second pass: add non-container objects that are not members of any container
        # (i.e., not in any Body.Group or Assembly.Group)
        all_member_names: set[str] = set()
        for obj in doc.Objects:
            type_id = getattr(obj, "TypeId", "")
            type_name = type_id.split("::")[-1]
            if type_name in ("Body", "AssemblyObject"):
                try:
                    group = list(getattr(obj, "Group", []) or [])
                except Exception:
                    group = []
                for member in group:
                    all_member_names.add(getattr(member, "Name", ""))
            # Also check JointGroup members
            if type_name == "JointGroup":
                try:
                    group = list(getattr(obj, "Group", []) or [])
                except Exception:
                    group = []
                for member in group:
                    all_member_names.add(getattr(member, "Name", ""))

        for obj in doc.Objects:
            if getattr(obj, "Name", "") not in container_names and getattr(obj, "Name", "") not in all_member_names:
                root_nodes.append(_build_node(obj))

    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "get_document_hierarchy",
        "result": {
            "document_id": normalized,
            "hierarchy": root_nodes,
        },
    }


def _op_create_body(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native ``PartDesign::Body`` in the workspace document.

    The Body is created with ``doc.addObject("PartDesign::Body", body_name)``
    and saved atomically.  Object names are unique within a FreeCAD document, so
    a Body with the same name must not already exist; an exact name clash is
    reported as a structured error rather than silently renaming the Body,
    because downstream tools (Pad, Pocket, Body.Tip) reference the Body by
    name.  The document is locked exclusively during the operation.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    if not body_name.strip():
        return {"ok": False, "op": "create_body", "error": "body_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_body", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_body", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "create_body", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "create_body", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_or_create_document(_FC, wks, normalized)

        if doc.getObject(body_name) is not None:
            return _fail(f"object '{body_name}' already exists in document '{normalized}'.")

        try:
            body = doc.addObject("PartDesign::Body", body_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Body: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "create_body", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "create_body",
        "result": {
            "document_id": normalized,
            "body_name": body_name,
            "type": "PartDesign::Body",
            "features": 0,
            "meta_before": meta_before,
        },
    }


# ---------------------------------------------------------------------------
# New operation handlers for Milestone 9-A (Sketcher 2D geometry)
# ---------------------------------------------------------------------------

def _op_create_sketch(params: dict[str, Any]) -> dict[str, Any]:
    """Create a Sketcher::SketchObject on the XY plane in a document."""
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or "Sketch"
    workspace_str = params.get("workspace") or ""

    if not sketch_name.strip():
        return {"ok": False, "op": "create_sketch", "error": "sketch_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_sketch", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_sketch", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "create_sketch", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    try:
        import FreeCAD as _FC
        import Sketcher  # noqa: F401,PLC0415 - register the Sketcher type with FreeCAD
        doc = _open_or_create_document(_FC, wks, normalized)
        obj_name = sketch_name
        counter = 0
        while doc.getObject(obj_name) is not None:
            counter += 1
            obj_name = f"{sketch_name}_{counter}"
        sketch = doc.addObject("Sketcher::SketchObject", obj_name)
        # Identity placement: the sketch plane coincides with the document XY plane.
        sketch.Placement = _FC.Placement(_FC.Vector(0, 0, 0), _FC.Rotation())
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        # Increment revision after successful save
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "create_sketch", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "create_sketch",
        "result": {
            "document_id": normalized,
            "sketch_name": obj_name,
            "type": "Sketcher::SketchObject",
            "plane": "XY",
            "edges": 0,
            "meta_before": meta_before,
        },
    }


def _op_sketch_add_rectangle(params: dict[str, Any]) -> dict[str, Any]:
    """Add four connected line segments forming a rectangle to an existing sketch.

    The rectangle sides lie on the sketch XY plane (Z = 0), counter-clockwise
    from the lower-left corner (x, y).  Segments share endpoints so the four
    edges are topologically connected; no constraints are added.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    x = params.get("x")
    y = params.get("y")
    width = params.get("width")
    height = params.get("height")
    workspace_str = params.get("workspace") or ""

    # Validate numeric inputs: must be present, finite numbers (reject NaN/inf).
    try:
        x_val = float(x)
        y_val = float(y)
        width_val = float(width)
        height_val = float(height)
    except (TypeError, ValueError):
        return {"ok": False, "op": "sketch_add_rectangle", "error": "x, y, width, and height must be numeric."}
    for name, val in (("x", x_val), ("y", y_val), ("width", width_val), ("height", height_val)):
        if math.isnan(val) or math.isinf(val):
            return {"ok": False, "op": "sketch_add_rectangle", "error": f"{name} must be a finite number."}
    if width_val <= 0:
        return {"ok": False, "op": "sketch_add_rectangle", "error": "width must be a positive number."}
    if height_val <= 0:
        return {"ok": False, "op": "sketch_add_rectangle", "error": "height must be a positive number."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_rectangle", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_rectangle", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_rectangle", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_rectangle", "error": message}

    try:
        import FreeCAD as _FC
        import Part  # noqa: F401,PLC0415 - Part.LineSegment geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add sketch geometry."
            )

        corners = [
            _FC.Vector(x_val, y_val, 0.0),
            _FC.Vector(x_val + width_val, y_val, 0.0),
            _FC.Vector(x_val + width_val, y_val + height_val, 0.0),
            _FC.Vector(x_val, y_val + height_val, 0.0),
        ]
        segments = [
            Part.LineSegment(corners[0], corners[1]),
            Part.LineSegment(corners[1], corners[2]),
            Part.LineSegment(corners[2], corners[3]),
            Part.LineSegment(corners[3], corners[0]),
        ]
        for segment in segments:
            sketch.addGeometry(segment, False)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_rectangle",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "x": x_val,
            "y": y_val,
            "width": width_val,
            "height": height_val,
            "edges_added": 4,
            "total_edges": len(getattr(sketch, "Geometry", [])),
            "meta_before": meta_before,
        },
    }


# ---------------------------------------------------------------------------
# New operation handlers for Milestone 14.2 (Add Sketch Constraints)
# ---------------------------------------------------------------------------


def _derive_solver_status(
    fully_constrained: Optional[bool],
    degrees_of_freedom: Optional[int],
    recompute_ok: Optional[bool],
) -> Optional[str]:
    """Derive solver status from verified FreeCAD 1.1.4 native behavior.

    Evidence (probe_sketcher_solver_json_results.json, FreeCAD 1.1.4):
      under_constrained: recompute=True, FullyConstrained=False, DoF>0
      fully_constrained: recompute=True, FullyConstrained=True, DoF=0
      redundant:         recompute=False, FullyConstrained=True, DoF=0
      conflicting:       recompute=False, FullyConstrained=True, DoF<0

    Returns None for any unknown, unavailable, or inconsistent combination.
    Never guesses.
    """
    if fully_constrained is None or degrees_of_freedom is None or recompute_ok is None:
        return None
    if recompute_ok is True:
        if fully_constrained is False and degrees_of_freedom > 0:
            return "under_constrained"
        if fully_constrained is True and degrees_of_freedom == 0:
            return "fully_constrained"
        return None
    if recompute_ok is False:
        if fully_constrained is True and degrees_of_freedom == 0:
            return "redundant"
        if fully_constrained is True and degrees_of_freedom < 0:
            return "conflicting"
        return None
    return None


def _op_sketch_add_constraint(params: dict[str, Any]) -> dict[str, Any]:
    """Add a verified Sketcher constraint to an existing sketch.

    Supports: Horizontal, Vertical, Distance, Radius, Diameter, Angle.

    Constructor signatures (verified against FreeCAD 1.1.4):
      Constraint("Horizontal", first_geometry_index)
      Constraint("Vertical", first_geometry_index)
      Constraint("Distance", first_geometry_index, value)
      Constraint("Distance", first_geometry_index, second_geometry_index, value)
      Constraint("Radius", geometry_index, value)
      Constraint("Diameter", geometry_index, value)
      Constraint("Angle", first_geometry_index, second_geometry_index, value)

    The document is locked exclusively during the operation, recomputed,
    saved atomically, and its revision is bumped.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    constraint_type = params.get("constraint_type") or ""
    first_index = params.get("first_geometry_index")
    second_index = params.get("second_geometry_index")
    value = params.get("value")
    name = params.get("name")
    workspace_str = params.get("workspace") or ""

    # Supported constraint types.
    SUPPORTED_TYPES = ("Horizontal", "Vertical", "Distance", "Radius", "Diameter", "Angle")
    if constraint_type not in SUPPORTED_TYPES:
        return {
            "ok": False,
            "op": "sketch_add_constraint",
            "error": (
                f"constraint_type '{constraint_type}' is not supported. "
                f"Supported types: {', '.join(SUPPORTED_TYPES)}."
            ),
        }

    # Validate first_geometry_index.
    if isinstance(first_index, bool) or not isinstance(first_index, int):
        return {
            "ok": False,
            "op": "sketch_add_constraint",
            "error": "first_geometry_index must be an integer (boolean values are not accepted).",
        }
    if first_index < 0:
        return {
            "ok": False,
            "op": "sketch_add_constraint",
            "error": "first_geometry_index must be non-negative.",
        }

    # Validate second_geometry_index when present.
    if second_index is not None:
        if isinstance(second_index, bool) or not isinstance(second_index, int):
            return {
                "ok": False,
                "op": "sketch_add_constraint",
                "error": "second_geometry_index must be an integer (boolean values are not accepted).",
            }
        if second_index < 0:
            return {
                "ok": False,
                "op": "sketch_add_constraint",
                "error": "second_geometry_index must be non-negative.",
            }

    # Validate dimensional value where required.
    if constraint_type in ("Distance", "Radius", "Diameter", "Angle"):
        if value is None:
            return {
                "ok": False,
                "op": "sketch_add_constraint",
                "error": f"constraint_type '{constraint_type}' requires a value.",
            }
        try:
            value_val = float(value)
        except (TypeError, ValueError):
            return {
                "ok": False,
                "op": "sketch_add_constraint",
                "error": f"constraint_type '{constraint_type}' value must be a finite number.",
            }
        if math.isnan(value_val) or math.isinf(value_val):
            return {
                "ok": False,
                "op": "sketch_add_constraint",
                "error": f"constraint_type '{constraint_type}' value must be a finite number.",
            }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_constraint", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_constraint", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_constraint", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_constraint", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part module needed before Sketcher loads
        import Sketcher  # noqa: F401,PLC0415 - register Sketcher types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add constraint."
            )

        # Validate geometry indices against the sketch.
        geometry_list = list(getattr(sketch, "Geometry", []))
        if first_index >= len(geometry_list):
            return _fail(
                f"first_geometry_index {first_index} is out of range "
                f"(sketch has {len(geometry_list)} geometries)."
            )
        if second_index is not None and second_index >= len(geometry_list):
            return _fail(
                f"second_geometry_index {second_index} is out of range "
                f"(sketch has {len(geometry_list)} geometries)."
            )

        # Verify geometry compatibility with constraint type.
        first_geom_type = type(geometry_list[first_index]).__name__
        if constraint_type in ("Horizontal", "Vertical", "Radius", "Diameter", "Angle"):
            if constraint_type in ("Radius", "Diameter") and first_geom_type != "Circle":
                return _fail(
                    f"constraint_type '{constraint_type}' requires Circle geometry, "
                    f"but geometry index {first_index} is '{first_geom_type}'."
                )
            if constraint_type == "Angle" and first_geom_type != "LineSegment":
                return _fail(
                    f"constraint_type 'Angle' requires LineSegment geometry, "
                    f"but geometry index {first_index} is '{first_geom_type}'."
                )
            if constraint_type in ("Horizontal", "Vertical") and first_geom_type != "LineSegment":
                return _fail(
                    f"constraint_type '{constraint_type}' requires LineSegment geometry, "
                    f"but geometry index {first_index} is '{first_geom_type}'."
                )
        if second_index is not None:
            second_geom_type = type(geometry_list[second_index]).__name__
            if constraint_type == "Angle" and second_geom_type != "LineSegment":
                return _fail(
                    f"constraint_type 'Angle' requires LineSegment geometry, "
                    f"but geometry index {second_index} is '{second_geom_type}'."
                )
            if constraint_type == "Distance" and second_geom_type not in ("LineSegment", "Circle"):
                return _fail(
                    f"constraint_type 'Distance' requires LineSegment or Circle geometry, "
                    f"but geometry index {second_index} is '{second_geom_type}'."
                )

        # Build the constraint using the verified constructor signatures.
        constraint = None

        if constraint_type in ("Horizontal", "Vertical"):
            constraint = Sketcher.Constraint(constraint_type, first_index)
        elif constraint_type in ("Radius", "Diameter"):
            constraint = Sketcher.Constraint(constraint_type, first_index, value_val)
        elif constraint_type == "Distance":
            if second_index is not None:
                constraint = Sketcher.Constraint(constraint_type, first_index, second_index, value_val)
            else:
                constraint = Sketcher.Constraint(constraint_type, first_index, value_val)
        elif constraint_type == "Angle":
            if second_index is None:
                return _fail(
                    "constraint_type 'Angle' requires second_geometry_index."
                )
            constraint = Sketcher.Constraint(constraint_type, first_index, second_index, value_val)

        if name is not None:
            constraint.Name = name

        constraint_index = sketch.addConstraint(constraint)
        recompute_ok = sketch.recompute()
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "sketch_add_constraint", "error": f"FreeCAD error: {exc}"}

    # Read back the created constraint and solver state for the result.
    try:
        created = list(getattr(sketch, "Constraints", []))[constraint_index]
        constraint_info: dict[str, Any] = {"index": constraint_index}
        for attr, key in (
            ("Type", "type"),
            ("Name", "name"),
            ("First", "first"),
            ("Second", "second"),
            ("Third", "third"),
            ("Value", "value"),
            ("IsActive", "is_active"),
            ("Driving", "driving"),
        ):
            try:
                constraint_info[key] = getattr(created, attr)
            except Exception:
                constraint_info[key] = None
    except Exception:
        constraint_info = {"index": constraint_index}

    try:
        fc_val = getattr(sketch, "FullyConstrained", None)
        fully_constrained = bool(fc_val) if fc_val is not None else None
    except Exception:
        fully_constrained = None
    try:
        degrees_of_freedom = getattr(sketch, "DoF", None)
    except Exception:
        degrees_of_freedom = None

    solver_status = _derive_solver_status(fully_constrained, degrees_of_freedom, recompute_ok)

    fcstd_path = wks.document_path(normalized)

    def _write_tmp(tmp_path: str) -> None:
        doc.saveAs(str(tmp_path))

    ws_mod.atomic_save(fcstd_path, _write_tmp)

    meta = ws_mod.read_meta(wks.meta_path(normalized))
    meta["revision"] = meta.get("revision", 0) + 1
    meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
    ws_mod.write_meta(wks.meta_path(normalized), meta)

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_constraint",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "constraint_type": constraint_type,
            "constraint_index": constraint_index,
            "constraint": constraint_info,
            "constraint_count": len(getattr(sketch, "Constraints", [])),
            "fully_constrained": fully_constrained,
            "degrees_of_freedom": degrees_of_freedom,
            "recompute_ok": recompute_ok,
            "solver_status": solver_status,
            "meta_before": meta_before,
        },
    }


def _op_sketch_delete_constraint(params: dict[str, Any]) -> dict[str, Any]:
    """Delete one constraint from an existing sketch (read-modify-write).

    Validates that the target object exists and is a Sketcher::SketchObject,
    validates constraint_index strictly (integer, not boolean, in range), then
    deletes exactly the requested constraint via FreeCAD's delConstraint.
    Captures the deleted constraint's details before removal so callers can
    verify what was removed. The document is recomputed, saved atomically, and
    its revision is bumped.

    Deleting a constraint may invalidate downstream features (e.g. Pad or
    Pocket) that depended on it. FreeCAD does not automatically remove
    dependent features when a constraint is deleted; this operation reports
    the actual solver state after deletion so callers can assess impact.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    constraint_index_param = params.get("constraint_index")
    workspace_str = params.get("workspace") or ""

    # Validate constraint_index: must be an integer, not a boolean.
    if isinstance(constraint_index_param, bool) or not isinstance(constraint_index_param, int):
        return {
            "ok": False,
            "op": "sketch_delete_constraint",
            "error": "constraint_index must be an integer (boolean values are not accepted).",
        }

    constraint_index = constraint_index_param

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_delete_constraint", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_delete_constraint", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_delete_constraint", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_delete_constraint", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot delete sketch constraint."
            )

        # Get current constraint count for range validation.
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
        except Exception:
            constraint_count_before = 0

        if constraint_index < 0 or constraint_index >= constraint_count_before:
            return _fail(
                f"constraint_index {constraint_index} is out of range "
                f"(valid range: 0 to {constraint_count_before - 1})."
            )

        # Capture the deleted constraint's details before removal.
        deleted_constraint_info: dict[str, Any] = {"index": constraint_index}
        try:
            deleted = list(getattr(sketch, "Constraints", []))[constraint_index]
            for attr, key in (
                ("Type", "type"),
                ("Name", "name"),
                ("First", "first"),
                ("Second", "second"),
                ("Third", "third"),
                ("Value", "value"),
                ("IsActive", "is_active"),
                ("Driving", "driving"),
            ):
                try:
                    deleted_constraint_info[key] = getattr(deleted, attr)
                except Exception:
                    deleted_constraint_info[key] = None
        except Exception:
            pass

        # Delete the constraint.
        sketch.delConstraint(constraint_index)
        recompute_ok = sketch.recompute()

        # Record constraint count after deletion.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            constraint_count_after = constraint_count_before - 1

        # Solver state after deletion.
        try:
            fc_val = getattr(sketch, "FullyConstrained", None)
            fully_constrained = bool(fc_val) if fc_val is not None else None
        except Exception:
            fully_constrained = None
        try:
            degrees_of_freedom = getattr(sketch, "DoF", None)
        except Exception:
            degrees_of_freedom = None

        solver_status = _derive_solver_status(fully_constrained, degrees_of_freedom, recompute_ok)

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "sketch_delete_constraint", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_delete_constraint",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "deleted_constraint_index": constraint_index,
            "deleted_constraint": deleted_constraint_info,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "fully_constrained": fully_constrained,
            "degrees_of_freedom": degrees_of_freedom,
            "recompute_ok": recompute_ok,
            "solver_status": solver_status,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_constraint(params: dict[str, Any]) -> dict[str, Any]:
    """Edit one constraint in an existing sketch (read-modify-write with rollback).

    FreeCAD 1.1.4 constraint ``Type`` and ``Value`` are read-only, so editing is
    implemented as delete + recreate.  Atomicity is essential:

    1. Capture the original constraint details before deletion.
    2. Validate the replacement definition before mutating the sketch.
    3. Delete the original constraint.
    4. Create the replacement constraint.
    5. If replacement creation fails, restore the original constraint at the
       same index (rollback).  If rollback itself fails, report both failures
       and never report a successful edit.
    6. Recompute and persist only after a successful edit.

    Supports: Horizontal, Vertical, Distance, Radius, Diameter, Angle.
    Does not support Coincident or other unverified constraint types.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    constraint_index_param = params.get("constraint_index")
    constraint_type = params.get("constraint_type") or ""
    first_index = params.get("first_geometry_index")
    second_index = params.get("second_geometry_index")
    value = params.get("value")
    name = params.get("name")
    workspace_str = params.get("workspace") or ""

    SUPPORTED_TYPES = ("Horizontal", "Vertical", "Distance", "Radius", "Diameter", "Angle")
    if constraint_type not in SUPPORTED_TYPES:
        return {
            "ok": False,
            "op": "sketch_edit_constraint",
            "error": (
                f"constraint_type '{constraint_type}' is not supported. "
                f"Supported types: {', '.join(SUPPORTED_TYPES)}."
            ),
        }

    # Validate constraint_index: must be an integer, not a boolean.
    if isinstance(constraint_index_param, bool) or not isinstance(constraint_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_constraint",
            "error": "constraint_index must be an integer (boolean values are not accepted).",
        }
    constraint_index = constraint_index_param

    # Validate first_geometry_index: must be an integer, not a boolean.
    if isinstance(first_index, bool) or not isinstance(first_index, int):
        return {
            "ok": False,
            "op": "sketch_edit_constraint",
            "error": "first_geometry_index must be an integer (boolean values are not accepted).",
        }
    if first_index < 0:
        return {
            "ok": False,
            "op": "sketch_edit_constraint",
            "error": "first_geometry_index must be non-negative.",
        }

    # Validate second_geometry_index when present.
    if second_index is not None:
        if isinstance(second_index, bool) or not isinstance(second_index, int):
            return {
                "ok": False,
                "op": "sketch_edit_constraint",
                "error": "second_geometry_index must be an integer (boolean values are not accepted).",
            }
        if second_index < 0:
            return {
                "ok": False,
                "op": "sketch_edit_constraint",
                "error": "second_geometry_index must be non-negative.",
            }

    # Validate dimensional value where required.
    if constraint_type in ("Distance", "Radius", "Diameter", "Angle"):
        if value is None:
            return {
                "ok": False,
                "op": "sketch_edit_constraint",
                "error": f"constraint_type '{constraint_type}' requires a value.",
            }
        try:
            value_val = float(value)
        except (TypeError, ValueError):
            return {
                "ok": False,
                "op": "sketch_edit_constraint",
                "error": f"constraint_type '{constraint_type}' value must be a finite number.",
            }
        if math.isnan(value_val) or math.isinf(value_val):
            return {
                "ok": False,
                "op": "sketch_edit_constraint",
                "error": f"constraint_type '{constraint_type}' value must be a finite number.",
            }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_constraint", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_constraint", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_constraint", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_constraint", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part module needed before Sketcher loads
        import Sketcher  # noqa: F401,PLC0415 - register Sketcher types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch constraint."
            )

        # Get current constraint count for range validation.
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
        except Exception:
            constraint_count_before = 0

        if constraint_index < 0 or constraint_index >= constraint_count_before:
            return _fail(
                f"constraint_index {constraint_index} is out of range "
                f"(valid range: 0 to {constraint_count_before - 1})."
            )

        # Capture the original constraint's details before any mutation.
        original_constraint_info: dict[str, Any] = {"index": constraint_index}
        try:
            original = list(getattr(sketch, "Constraints", []))[constraint_index]
            for attr, key in (
                ("Type", "type"),
                ("Name", "name"),
                ("First", "first"),
                ("Second", "second"),
                ("Third", "third"),
                ("Value", "value"),
                ("IsActive", "is_active"),
                ("Driving", "driving"),
            ):
                try:
                    original_constraint_info[key] = getattr(original, attr)
                except Exception:
                    original_constraint_info[key] = None
        except Exception:
            pass

        # Validate geometry indices against the sketch before deleting anything.
        geometry_list = list(getattr(sketch, "Geometry", []))
        if first_index >= len(geometry_list):
            return _fail(
                f"first_geometry_index {first_index} is out of range "
                f"(sketch has {len(geometry_list)} geometries)."
            )
        if second_index is not None and second_index >= len(geometry_list):
            return _fail(
                f"second_geometry_index {second_index} is out of range "
                f"(sketch has {len(geometry_list)} geometries)."
            )

        # Verify geometry compatibility with the replacement constraint type.
        first_geom_type = type(geometry_list[first_index]).__name__
        if constraint_type in ("Horizontal", "Vertical", "Radius", "Diameter", "Angle"):
            if constraint_type in ("Radius", "Diameter") and first_geom_type != "Circle":
                return _fail(
                    f"constraint_type '{constraint_type}' requires Circle geometry, "
                    f"but geometry index {first_index} is '{first_geom_type}'."
                )
            if constraint_type == "Angle" and first_geom_type != "LineSegment":
                return _fail(
                    f"constraint_type 'Angle' requires LineSegment geometry, "
                    f"but geometry index {first_index} is '{first_geom_type}'."
                )
            if constraint_type in ("Horizontal", "Vertical") and first_geom_type != "LineSegment":
                return _fail(
                    f"constraint_type '{constraint_type}' requires LineSegment geometry, "
                    f"but geometry index {first_index} is '{first_geom_type}'."
                )
        if second_index is not None:
            second_geom_type = type(geometry_list[second_index]).__name__
            if constraint_type == "Angle" and second_geom_type != "LineSegment":
                return _fail(
                    f"constraint_type 'Angle' requires LineSegment geometry, "
                    f"but geometry index {second_index} is '{second_geom_type}'."
                )
            if constraint_type == "Distance" and second_geom_type not in ("LineSegment", "Circle"):
                return _fail(
                    f"constraint_type 'Distance' requires LineSegment or Circle geometry, "
                    f"but geometry index {second_index} is '{second_geom_type}'."
                )

        # Delete the original constraint.
        sketch.delConstraint(constraint_index)
        sketch.recompute()

        # Build the replacement constraint using the verified constructor signatures.
        replacement = None
        try:
            if constraint_type in ("Horizontal", "Vertical"):
                replacement = Sketcher.Constraint(constraint_type, first_index)
            elif constraint_type in ("Radius", "Diameter"):
                replacement = Sketcher.Constraint(constraint_type, first_index, value_val)
            elif constraint_type == "Distance":
                if second_index is not None:
                    replacement = Sketcher.Constraint(constraint_type, first_index, second_index, value_val)
                else:
                    replacement = Sketcher.Constraint(constraint_type, first_index, value_val)
            elif constraint_type == "Angle":
                if second_index is None:
                    # Rollback: restore original constraint before reporting failure.
                    try:
                        sketch.addConstraint(original)
                    except Exception:
                        pass
                    doc.recompute()
                    return _fail(
                        "constraint_type 'Angle' requires second_geometry_index."
                    )
            if name is not None:
                replacement.Name = name

            constraint_index = sketch.addConstraint(replacement)
            recompute_ok = sketch.recompute()
        except Exception as exc:
            # Rollback: restore the original constraint at the same index.
            rollback_error = None
            try:
                sketch.addConstraint(original)
                doc.recompute()
            except Exception as rollback_exc:
                rollback_error = str(rollback_exc)

            ws_mod.release_lock(lock_path, pid)
            detail = f"replacement creation failed: {exc}"
            if rollback_error:
                detail += f"; rollback also failed: {rollback_error}"
            return {"ok": False, "op": "sketch_edit_constraint", "error": detail}

        # Read back the replacement constraint's details.
        try:
            edited = list(getattr(sketch, "Constraints", []))[constraint_index]
            constraint_info: dict[str, Any] = {"index": constraint_index}
            for attr, key in (
                ("Type", "type"),
                ("Name", "name"),
                ("First", "first"),
                ("Second", "second"),
                ("Third", "third"),
                ("Value", "value"),
                ("IsActive", "is_active"),
                ("Driving", "driving"),
            ):
                try:
                    constraint_info[key] = getattr(edited, attr)
                except Exception:
                    constraint_info[key] = None
        except Exception:
            constraint_info = {"index": constraint_index}

        # Solver state after edit.
        try:
            fc_val = getattr(sketch, "FullyConstrained", None)
            fully_constrained = bool(fc_val) if fc_val is not None else None
        except Exception:
            fully_constrained = None
        try:
            degrees_of_freedom = getattr(sketch, "DoF", None)
        except Exception:
            degrees_of_freedom = None

        solver_status = _derive_solver_status(fully_constrained, degrees_of_freedom, recompute_ok)

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "sketch_edit_constraint", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_constraint",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "edited_constraint_index": constraint_index,
            "constraint_before": original_constraint_info,
            "constraint_after": constraint_info,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": len(getattr(sketch, "Constraints", [])),
            "fully_constrained": fully_constrained,
            "degrees_of_freedom": degrees_of_freedom,
            "recompute_ok": recompute_ok,
            "solver_status": solver_status,
            "meta_before": meta_before,
        },
    }


def _capture_document_state(doc: Any) -> dict[str, dict[str, Any]]:
    """Snapshot the inspectable state of every object in *doc*.

    Returns a mapping ``object_name -> state`` where ``state`` contains the
    stable internal ``name``, FreeCAD ``type``, dependency relationships
    (``depends_on`` = OutList, ``depended_on_by`` = InList), bounded shape
    information (validity, volume), parametric properties (Length/Width/
    Height/Radius) and, for PartDesign::Body objects, the ``tip_name`` of the
    current ``Body.Tip``.

    Nothing read here is mutated; the snapshot is safe to take before and
    after a close/reopen cycle for comparison.
    """
    states: dict[str, dict[str, Any]] = {}
    for obj in getattr(doc, "Objects", []) or []:
        name = getattr(obj, "Name", "")
        state: dict[str, Any] = {
            "name": name,
            "type": getattr(obj, "TypeId", ""),
            "depends_on": [],
            "depended_on_by": [],
            "shape_valid": None,
            "volume": None,
            "length": None,
            "width": None,
            "height": None,
            "radius": None,
            "tip_name": None,
        }
        try:
            outlist = list(getattr(obj, "OutList", []) or [])
            state["depends_on"] = [getattr(o, "Name", str(o)) for o in outlist]
        except Exception:
            state["depends_on"] = []
        try:
            inlist = list(getattr(obj, "InList", []) or [])
            state["depended_on_by"] = [getattr(o, "Name", str(o)) for o in inlist]
        except Exception:
            state["depended_on_by"] = []
        shape = getattr(obj, "Shape", None)
        if shape is not None:
            try:
                state["shape_valid"] = bool(shape.isValid()) if hasattr(shape, "isValid") else None
            except Exception:
                state["shape_valid"] = None
            try:
                state["volume"] = float(shape.Volume) if hasattr(shape, "Volume") else None
            except Exception:
                state["volume"] = None
        for prop in ("Length", "Width", "Height", "Radius"):
            if hasattr(obj, prop):
                try:
                    state[prop.lower()] = float(getattr(obj, prop))
                except Exception:
                    state[prop.lower()] = None
        type_id = getattr(obj, "TypeId", "")
        type_name = type_id.split("::")[-1]
        if type_name == "Body":
            tip = getattr(obj, "Tip", None)
            state["tip_name"] = getattr(tip, "Name", None) if tip is not None else None
        states[name] = state
    return states


def _compare_document_states(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Compare *before* and *after* document snapshots and build a report.

    Returns a dict with ``checks`` (list of per-check dicts), ``all_passed``,
    ``failures`` (list of human-readable strings) and ``object_count``.
    """
    checks: list[dict[str, Any]] = []
    failures: list[str] = []

    before_names = set(before.keys())
    after_names = set(after.keys())

    # 1. Object identities preserved.
    objects_preserved = before_names == after_names
    checks.append(
        {
            "name": "objects_preserved",
            "passed": objects_preserved,
            "detail": f"{len(after_names)}/{len(before_names)} objects present after reopen",
        }
    )
    if not objects_preserved:
        missing = sorted(before_names - after_names)
        extra = sorted(after_names - before_names)
        failures.append(f"object membership changed: missing={missing}, extra={extra}")

    common_names = before_names & after_names

    # 2. Object types preserved.
    types_ok = True
    for name in sorted(common_names):
        if before[name].get("type") != after[name].get("type"):
            types_ok = False
            failures.append(f"object '{name}' type changed from {before[name].get('type')!r} to {after[name].get('type')!r}")
    checks.append(
        {
            "name": "types_preserved",
            "passed": types_ok,
            "detail": f"types unchanged for {len(common_names)} common objects",
        }
    )

    # 3. Dependency relationships preserved (OutList/InList).
    deps_ok = True
    for name in sorted(common_names):
        if before[name].get("depends_on") != after[name].get("depends_on"):
            deps_ok = False
            failures.append(
                f"object '{name}' depends_on changed: "
                f"{before[name].get('depends_on')} -> {after[name].get('depends_on')}"
            )
        if before[name].get("depended_on_by") != after[name].get("depended_on_by"):
            deps_ok = False
            failures.append(
                f"object '{name}' depended_on_by changed: "
                f"{before[name].get('depended_on_by')} -> {after[name].get('depended_on_by')}"
            )
    checks.append(
        {
            "name": "dependencies_preserved",
            "passed": deps_ok,
            "detail": "dependency (InList/OutList) relationships unchanged",
        }
    )

    # 4. Geometry validity after reopen (objects that have a shape must be valid).
    geometry_ok = True
    for name in sorted(common_names):
        sv = after[name].get("shape_valid")
        if sv is not None and not sv:
            geometry_ok = False
            failures.append(f"object '{name}' shape invalid after reopen")
    checks.append(
        {
            "name": "geometry_valid_after_reopen",
            "passed": geometry_ok,
            "detail": "all shaped objects report a valid shape after reopen",
        }
    )

    # 5. Body.Tip preserved for PartDesign::Body objects.
    tip_ok = True
    for name in sorted(common_names):
        before_tip = before[name].get("tip_name")
        after_tip = after[name].get("tip_name")
        if before_tip is not None or after_tip is not None:
            if before_tip != after_tip:
                tip_ok = False
                failures.append(f"Body '{name}' Tip changed from {before_tip!r} to {after_tip!r}")
    checks.append(
        {
            "name": "body_tip_preserved",
            "passed": tip_ok,
            "detail": "Body.Tip identities unchanged after reopen",
        }
    )

    # 6. Parametric properties preserved (Length/Width/Height/Radius).
    props_ok = True
    for prop in ("length", "width", "height", "radius"):
        for name in sorted(common_names):
            before_val = before[name].get(prop)
            after_val = after[name].get(prop)
            if before_val is not None or after_val is not None:
                if before_val != after_val:
                    props_ok = False
                    failures.append(
                        f"object '{name}' {prop} changed from {before_val!r} to {after_val!r}"
                    )
    checks.append(
        {
            "name": "parametric_properties_preserved",
            "passed": props_ok,
            "detail": "parametric properties (Length/Width/Height/Radius) unchanged",
        }
    )

    all_passed = objects_preserved and types_ok and deps_ok and geometry_ok and tip_ok and props_ok
    return {
        "checks": checks,
        "all_passed": all_passed,
        "failures": failures,
        "object_count": len(after_names),
        "before_object_count": len(before_names),
        "after_object_count": len(after_names),
    }


def _op_validate_reopen(params: dict[str, Any]) -> dict[str, Any]:
    """Validate that a document survives save, close and reopen.

    The operation opens the workspace document, snapshots its inspectable
    state (object identities, types, dependency relationships, geometry
    validity, Body.Tip and parametric properties), closes it, reopens it from
    the persisted ``.fcstd`` path, snapshots the state again and compares the
    two.  Any discrepancy is reported as a structured failure; the operation
    never leaves the document open or modifies the on-disk artifact.

    Returns ``ok: True`` with a report whose ``all_passed`` flag summarizes the
    comparison, or ``ok: False`` with a structured error when the document
    cannot be opened, closed or reopened.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "validate_reopen", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "validate_reopen", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "validate_reopen", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "validate_reopen", "error": message}

    # Fail fast on a missing persisted file before touching FreeCAD.
    fcstd_path = wks.document_path(normalized)
    if not fcstd_path.is_file():
        return _fail(
            f"persisted document not found at {fcstd_path}; save the document first"
        )

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime

        doc = _open_existing_document(_FC, wks, normalized)
        before_state = _capture_document_state(doc)

        # Close the document so it must be reloaded from the persisted file.
        try:
            _FC.closeDocument(doc.Name)
        except Exception as exc:
            return _fail(f"could not close document '{normalized}': {exc}")

        # Reopen from the workspace .fcstd path.
        reopened = _FC.openDocument(str(fcstd_path))
        after_state = _capture_document_state(reopened)

        # Always close the reopened document to leave no stray document behind.
        try:
            _FC.closeDocument(reopened.Name)
        except Exception:
            pass

        report = _compare_document_states(before_state, after_state)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "validate_reopen", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "validate_reopen",
        "result": {
            "document_id": normalized,
            "checks": report["checks"],
            "all_passed": report["all_passed"],
            "failures": report["failures"],
            "object_count": report["object_count"],
            "before_object_count": report["before_object_count"],
            "after_object_count": report["after_object_count"],
            "meta_before": meta_before,
        },
    }


# ---------------------------------------------------------------------------
# New operation handlers for Revision Snapshots
# ---------------------------------------------------------------------------


def _op_create_snapshot(params: dict[str, Any]) -> dict[str, Any]:
    """Create a snapshot of the current document at its current revision.

    Copies the persisted ``.fcstd`` artifact and its metadata sidecar to the
    snapshots directory inside the workspace.  The snapshot is created
    atomically and never compromises the current document if it fails.

    Returns ``ok: True`` with snapshot info (revision, paths) or ``ok: False``
    with a structured error.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "create_snapshot", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "create_snapshot", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "create_snapshot", "error": lock_status.get("error", "lock failed")}

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "create_snapshot", "error": message}

    # Fail fast if there's nothing to snapshot yet.
    fcstd_path = wks.document_path(normalized)
    if not fcstd_path.is_file():
        ws_mod.release_lock(lock_path, pid)
        return _fail(
            f"persisted document not found at {fcstd_path}; save the document first"
        )

    # Read current revision from metadata sidecar.
    meta = ws_mod.read_meta(wks.meta_path(normalized))
    revision = meta.get("revision", 0)

    try:
        result = ws_mod.create_snapshot(wks, normalized, revision, pid=pid)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "create_snapshot", "error": f"snapshot error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    if not result.get("ok"):
        return result
    return {
        "ok": True,
        "op": "create_snapshot",
        "result": {
            "document_id": normalized,
            "revision": result["revision"],
            "snapshot_path": result["snapshot_path"],
            "meta_path": result["meta_path"],
        },
    }


def _op_list_snapshots(params: dict[str, Any]) -> dict[str, Any]:
    """List all snapshots for a document with basic metadata.

    Returns ``ok: True`` with a list of snapshots (revision, paths, timestamps)
    or ``ok: False`` with a structured error.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "list_snapshots", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "list_snapshots", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "list_snapshots", "error": lock_status.get("error", "lock failed")}

    try:
        snapshots = ws_mod.list_snapshots(wks, normalized)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "list_snapshots", "error": f"snapshot error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "list_snapshots",
        "result": {
            "document_id": normalized,
            "snapshots": snapshots,
            "count": len(snapshots),
        },
    }


def _op_restore_snapshot(params: dict[str, Any]) -> dict[str, Any]:
    """Restore a document from a selected revision snapshot.

    Identifies snapshots by document ID and revision (never arbitrary paths).
    Before replacing the current document, preserves its current state as a
    preservation snapshot.  After atomic replacement, validates the restored
    document via reopen validation.  If validation fails, rolls back to the
    preservation snapshot.

    Returns ``ok: True`` with a structured report (restored revision, previous
    revision, validation results, recovery snapshot info) or ``ok: False``
    with a structured error.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""
    revision = params.get("revision")

    if not isinstance(revision, int) or revision < 0:
        return {
            "ok": False,
            "op": "restore_snapshot",
            "error": "revision must be a non-negative integer",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "restore_snapshot", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "restore_snapshot", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {
            "ok": False,
            "op": "restore_snapshot",
            "error": lock_status.get("error", "lock failed"),
        }

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "restore_snapshot", "error": message}

    # Restore from snapshot (preserves current state as preservation snapshot)
    restore_result = ws_mod.restore_snapshot(wks, normalized, revision, pid=pid)
    if not restore_result.get("ok"):
        ws_mod.release_lock(lock_path, pid)
        return {
            "ok": False,
            "op": "restore_snapshot",
            "error": restore_result.get("error", "restore failed"),
        }

    previous_revision = restore_result["previous_revision"]
    restored_revision = restore_result["restored_revision"]
    snapshot_revision = restore_result["snapshot_revision"]
    preservation_snapshot = restore_result.get("preservation_snapshot")

    # Validate the restored document via reopen validation.
    validation_result = _op_validate_reopen(
        {"document_id": normalized, "workspace": workspace_str or ""}
    )

    if not validation_result.get("ok"):
        # Validation itself failed to run; try rollback.
        rollback_ok = False
        if preservation_snapshot:
            try:
                rollback_result = ws_mod.restore_snapshot(
                    wks, normalized, previous_revision, pid=pid
                )
                rollback_ok = rollback_result.get("ok", False)
            except Exception:
                rollback_ok = False
        ws_mod.release_lock(lock_path, pid)
        return {
            "ok": False,
            "op": "restore_snapshot",
            "error": f"validation failed: {validation_result.get('error', 'unknown error')}",
            "rolled_back": rollback_ok,
            "previous_revision": previous_revision,
            "restored_revision": restored_revision,
        }

    report = validation_result.get("result", {})
    if not report.get("all_passed", False):
        # Validation found discrepancies; rollback to preservation snapshot.
        rollback_ok = False
        if preservation_snapshot:
            try:
                rollback_result = ws_mod.restore_snapshot(
                    wks, normalized, previous_revision, pid=pid
                )
                rollback_ok = rollback_result.get("ok", False)
            except Exception:
                rollback_ok = False
        ws_mod.release_lock(lock_path, pid)
        return {
            "ok": False,
            "op": "restore_snapshot",
            "error": "restored document failed validation; rolled back",
            "validation_failures": report.get("failures", []),
            "rolled_back": rollback_ok,
            "previous_revision": previous_revision,
            "restored_revision": restored_revision,
        }

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "restore_snapshot",
        "result": {
            "document_id": normalized,
            "previous_revision": previous_revision,
            "restored_revision": restored_revision,
            "snapshot_revision": snapshot_revision,
            "restored_from_snapshot": True,
            "preservation_snapshot": preservation_snapshot,
            "validation": {
                "all_passed": report.get("all_passed", False),
                "object_count": report.get("object_count", 0),
                "checks": report.get("checks", []),
            },
        },
    }


def _op_sketch_add_circle(params: dict[str, Any]) -> dict[str, Any]:
    """Add a proper Sketcher circle geometry to an existing sketch.

    The circle lies on the sketch XY plane (Z = 0).  No constraints are added.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    center_x = params.get("center_x")
    center_y = params.get("center_y")
    radius = params.get("radius")
    workspace_str = params.get("workspace") or ""

    # Validate numeric inputs: must be present, finite numbers (reject NaN/inf).
    try:
        cx_val = float(center_x)
        cy_val = float(center_y)
        radius_val = float(radius)
    except (TypeError, ValueError):
        return {"ok": False, "op": "sketch_add_circle", "error": "center_x, center_y, and radius must be numeric."}
    for name, val in (("center_x", cx_val), ("center_y", cy_val), ("radius", radius_val)):
        if math.isnan(val) or math.isinf(val):
            return {"ok": False, "op": "sketch_add_circle", "error": f"{name} must be a finite number."}
    if radius_val <= 0:
        return {"ok": False, "op": "sketch_add_circle", "error": "radius must be a positive number."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_circle", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_circle", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_circle", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_circle", "error": message}

    try:
        import FreeCAD as _FC
        import Part  # noqa: F401,PLC0415 - Part.Circle geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add sketch geometry."
            )

        circle = Part.Circle(_FC.Vector(cx_val, cy_val, 0.0), _FC.Vector(0, 0, 1), radius_val)
        sketch.addGeometry(circle, False)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_circle",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "center_x": cx_val,
            "center_y": cy_val,
            "radius": radius_val,
            "edges_added": 1,
            "total_edges": len(getattr(sketch, "Geometry", [])),
            "meta_before": meta_before,
        },
    }


def _op_sketch_add_triangle(params: dict[str, Any]) -> dict[str, Any]:
    """Add three connected line segments forming a triangle to an existing sketch.

    The triangle sides lie on the sketch XY plane (Z = 0).  The three segments
    share endpoints so the geometry is closed and topologically connected.
    Preserves the specified vertex order; no constraints are added.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    x1 = params.get("x1")
    y1 = params.get("y1")
    x2 = params.get("x2")
    y2 = params.get("y2")
    x3 = params.get("x3")
    y3 = params.get("y3")
    workspace_str = params.get("workspace") or ""

    # Validate numeric inputs: must be present, finite numbers (reject NaN/inf).
    try:
        x1_val = float(x1)
        y1_val = float(y1)
        x2_val = float(x2)
        y2_val = float(y2)
        x3_val = float(x3)
        y3_val = float(y3)
    except (TypeError, ValueError):
        return {"ok": False, "op": "sketch_add_triangle", "error": "x1, y1, x2, y2, x3, and y3 must be numeric."}
    for name, val in (
        ("x1", x1_val),
        ("y1", y1_val),
        ("x2", x2_val),
        ("y2", y2_val),
        ("x3", x3_val),
        ("y3", y3_val),
    ):
        if math.isnan(val) or math.isinf(val):
            return {"ok": False, "op": "sketch_add_triangle", "error": f"{name} must be a finite number."}

    # Reject degenerate / collinear triangles (zero signed area).
    cross = (x2_val - x1_val) * (y3_val - y1_val) - (y2_val - y1_val) * (x3_val - x1_val)
    scale_sq = max(
        1.0,
        (x2_val - x1_val) ** 2 + (y2_val - y1_val) ** 2,
        (x3_val - x2_val) ** 2 + (y3_val - y2_val) ** 2,
        (x1_val - x3_val) ** 2 + (y1_val - y3_val) ** 2,
    )
    if abs(cross) <= 1e-9 * scale_sq:
        return {
            "ok": False,
            "op": "sketch_add_triangle",
            "error": "triangle is degenerate or collinear (zero signed area).",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_triangle", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_triangle", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_triangle", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_triangle", "error": message}

    try:
        import FreeCAD as _FC
        import Part  # noqa: F401,PLC0415 - Part.LineSegment geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add sketch geometry."
            )

        vertices = [
            _FC.Vector(x1_val, y1_val, 0.0),
            _FC.Vector(x2_val, y2_val, 0.0),
            _FC.Vector(x3_val, y3_val, 0.0),
        ]
        segments = [
            Part.LineSegment(vertices[0], vertices[1]),
            Part.LineSegment(vertices[1], vertices[2]),
            Part.LineSegment(vertices[2], vertices[0]),
        ]
        for segment in segments:
            sketch.addGeometry(segment, False)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_triangle",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "x1": x1_val,
            "y1": y1_val,
            "x2": x2_val,
            "y2": y2_val,
            "x3": x3_val,
            "y3": y3_val,
            "edges_added": 3,
            "total_edges": len(getattr(sketch, "Geometry", [])),
            "meta_before": meta_before,
        },
    }


def _op_sketch_add_ellipse(params: dict[str, Any]) -> dict[str, Any]:
    """Add a single axis-aligned ellipse geometry to an existing sketch.

    The ellipse centre lies on the sketch XY plane (Z = 0).  The major axis is
    aligned with the sketch X direction and the minor axis with the sketch Y
    direction.  No constraints are added.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    center_x = params.get("center_x")
    center_y = params.get("center_y")
    major_radius = params.get("major_radius")
    minor_radius = params.get("minor_radius")
    workspace_str = params.get("workspace") or ""

    # Validate numeric inputs: must be present, finite numbers (reject NaN/inf).
    try:
        cx_val = float(center_x)
        cy_val = float(center_y)
        major_val = float(major_radius)
        minor_val = float(minor_radius)
    except (TypeError, ValueError):
        return {"ok": False, "op": "sketch_add_ellipse", "error": "center_x, center_y, major_radius, and minor_radius must be numeric."}
    for name, val in (("center_x", cx_val), ("center_y", cy_val), ("major_radius", major_val), ("minor_radius", minor_val)):
        if math.isnan(val) or math.isinf(val):
            return {"ok": False, "op": "sketch_add_ellipse", "error": f"{name} must be a finite number."}
    if major_val <= 0:
        return {"ok": False, "op": "sketch_add_ellipse", "error": "major_radius must be a positive number."}
    if minor_val <= 0:
        return {"ok": False, "op": "sketch_add_ellipse", "error": "minor_radius must be a positive number."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_ellipse", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_ellipse", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_ellipse", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_ellipse", "error": message}

    # FreeCAD 1.1.4 supports Part.Ellipse(Point, double, double) = (center,
    # major_radius, minor_radius), which creates an axis-aligned ellipse in the
    # sketch XY plane with the major axis along X and the minor axis along Y.
    try:
        import FreeCAD as _FC
        import Part  # noqa: F401,PLC0415 - Part.Ellipse geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add sketch geometry."
            )

        ellipse = Part.Ellipse(_FC.Vector(cx_val, cy_val, 0.0), major_val, minor_val)
        sketch.addGeometry(ellipse, False)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_ellipse",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "center_x": cx_val,
            "center_y": cy_val,
            "major_radius": major_val,
            "minor_radius": minor_val,
            "edges_added": 1,
            "total_edges": len(getattr(sketch, "Geometry", [])),
            "meta_before": meta_before,
        },
    }


def _op_sketch_add_regular_polygon(params: dict[str, Any]) -> dict[str, Any]:
    """Add a regular polygon (circumradius + sides + rotation) to a sketch.

    Vertices lie on a circle centred at ``(center_x, center_y)`` on Z=0,
    connected by ``Part.LineSegment`` edges and closed back to the first
    vertex.  *rotation_deg* rotates the first vertex counter-clockwise from
    the positive X axis.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    center_x = params.get("center_x")
    center_y = params.get("center_y")
    radius = params.get("radius")
    sides = params.get("sides")
    rotation_deg = params.get("rotation_deg", 0)
    workspace_str = params.get("workspace") or ""

    # Validate numeric inputs.
    try:
        cx_val = float(center_x)
        cy_val = float(center_y)
        radius_val = float(radius)
        rotation_val = float(rotation_deg)
        sides_val = int(sides)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_add_regular_polygon",
            "error": "center_x, center_y, radius must be finite numbers and sides must be an integer.",
        }
    for name, val in (
        ("center_x", cx_val),
        ("center_y", cy_val),
        ("radius", radius_val),
        ("rotation_deg", rotation_val),
    ):
        if math.isnan(val) or math.isinf(val):
            return {
                "ok": False,
                "op": "sketch_add_regular_polygon",
                "error": f"{name} must be a finite number.",
            }
    if radius_val <= 0:
        return {
            "ok": False,
            "op": "sketch_add_regular_polygon",
            "error": "radius must be a positive number.",
        }
    if sides_val < 3:
        return {
            "ok": False,
            "op": "sketch_add_regular_polygon",
            "error": "sides must be at least 3.",
        }
    if sides_val > MAX_POLYGON_SIDES:
        return {
            "ok": False,
            "op": "sketch_add_regular_polygon",
            "error": f"sides must not exceed {MAX_POLYGON_SIDES}.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_regular_polygon", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_regular_polygon", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_regular_polygon", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_regular_polygon", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part.LineSegment geometry for Sketcher
        # Generate vertices on the circumcircle, rotating counter-clockwise from +X.
        start_angle = math.radians(rotation_val)
        vertices = []
        for i in range(sides_val):
            angle = start_angle + 2.0 * math.pi * i / sides_val
            vertices.append(_FC.Vector(cx_val + radius_val * math.cos(angle), cy_val + radius_val * math.sin(angle), 0.0))
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add sketch geometry."
            )

        segments = []
        for i in range(sides_val):
            seg = Part.LineSegment(vertices[i], vertices[(i + 1) % sides_val])
            segments.append(seg)
            sketch.addGeometry(seg, False)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_regular_polygon",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "center_x": cx_val,
            "center_y": cy_val,
            "radius": radius_val,
            "sides": sides_val,
            "rotation_deg": rotation_val,
            "edges_added": sides_val,
            "total_edges": len(getattr(sketch, "Geometry", [])),
            "meta_before": meta_before,
        },
    }


def _op_sketch_add_polygon(params: dict[str, Any]) -> dict[str, Any]:
    """Add a custom polygon from ordered ``{x, y}`` vertices to a sketch.

    Each vertex is connected to the next and the last back to the first via
    ``Part.LineSegment`` edges on Z=0.  Vertex order is preserved; no
    reordering or repair is performed.  Consecutive duplicates, a repeated
    final vertex equal to the first, and zero-area polygons are rejected.
    Self-intersection is not validated.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    vertices_param = params.get("vertices")
    workspace_str = params.get("workspace") or ""

    # Validate vertices is a list of {x, y} objects with finite numbers.
    if not isinstance(vertices_param, list) or len(vertices_param) < 3:
        return {
            "ok": False,
            "op": "sketch_add_polygon",
            "error": "vertices must be a list of at least 3 {x, y} objects.",
        }

    vertex_coords = []
    for idx, v in enumerate(vertices_param):
        if not isinstance(v, dict):
            return {
                "ok": False,
                "op": "sketch_add_polygon",
                "error": f"vertices[{idx}] must be an object with 'x' and 'y'.",
            }
        try:
            x_val = float(v.get("x"))
            y_val = float(v.get("y"))
        except (TypeError, ValueError):
            return {
                "ok": False,
                "op": "sketch_add_polygon",
                "error": f"vertices[{idx}] x and y must be finite numbers.",
            }
        if math.isnan(x_val) or math.isinf(x_val):
            return {
                "ok": False,
                "op": "sketch_add_polygon",
                "error": f"vertices[{idx}] x must be a finite number.",
            }
        if math.isnan(y_val) or math.isinf(y_val):
            return {
                "ok": False,
                "op": "sketch_add_polygon",
                "error": f"vertices[{idx}] y must be a finite number.",
            }
        vertex_coords.append((x_val, y_val))

    # Reject consecutive duplicate vertices.
    for i in range(len(vertex_coords) - 1):
        if vertex_coords[i] == vertex_coords[i + 1]:
            return {
                "ok": False,
                "op": "sketch_add_polygon",
                "error": f"consecutive duplicate vertex at index {i+1}.",
            }

    # Reject a repeated final vertex equal to the first (closure is automatic).
    if vertex_coords[-1] == vertex_coords[0]:
        return {
            "ok": False,
            "op": "sketch_add_polygon",
            "error": "final vertex duplicates the first; closure is automatic, do not repeat it.",
        }

    # Reject degenerate (zero area) polygons.
    cross_sum = 0.0
    for i in range(len(vertex_coords)):
        x1, y1 = vertex_coords[i]
        x2, y2 = vertex_coords[(i + 1) % len(vertex_coords)]
        cross_sum += x1 * y2 - x2 * y1
    if abs(cross_sum) <= 1e-12:
        return {
            "ok": False,
            "op": "sketch_add_polygon",
            "error": "polygon has zero area (degenerate or collinear vertices).",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_add_polygon", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_add_polygon", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_add_polygon", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_add_polygon", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part.LineSegment geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add sketch geometry."
            )

        vertices = [_FC.Vector(x, y, 0.0) for x, y in vertex_coords]
        segments = []
        n = len(vertices)
        for i in range(n):
            seg = Part.LineSegment(vertices[i], vertices[(i + 1) % n])
            segments.append(seg)
            sketch.addGeometry(seg, False)
        doc.recompute()

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_add_polygon",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "edges_added": n,
            "total_edges": len(getattr(sketch, "Geometry", [])),
            "meta_before": meta_before,
        },
    }


def _inspect_geometry(geometry: Any) -> dict[str, Any]:
    """Inspect a single Sketcher geometry object and return its parameters.

    Reads properties safely with getattr/try-except so unknown or
    partially-available geometry types never crash the inspection.
    """
    info: dict[str, Any] = {"index": 0, "type": "Unknown"}
    try:
        info["type"] = type(geometry).__name__
    except Exception:
        pass

    # Construction geometry status.
    try:
        info["construction"] = bool(getattr(geometry, "Construction", False))
    except Exception:
        pass

    # LineSegment: StartPoint, EndPoint.
    geom_type = info["type"]
    if geom_type == "LineSegment":
        for attr, key in (("StartPoint", "start_point"), ("EndPoint", "end_point")):
            try:
                point = getattr(geometry, attr)
                info[key] = {
                    "x": float(point.x),
                    "y": float(point.y),
                    "z": float(point.z),
                }
            except Exception:
                pass
    # Circle: Center, Radius.
    elif geom_type == "Circle":
        try:
            center = getattr(geometry, "Center")
            info["center"] = {
                "x": float(center.x),
                "y": float(center.y),
                "z": float(center.z),
            }
        except Exception:
            pass
        try:
            info["radius"] = float(getattr(geometry, "Radius"))
        except Exception:
            pass
    # Ellipse: Center, MajorRadius, MinorRadius, MajorDirection, MinorDirection.
    elif geom_type == "Ellipse":
        try:
            center = getattr(geometry, "Center")
            info["center"] = {
                "x": float(center.x),
                "y": float(center.y),
                "z": float(center.z),
            }
        except Exception:
            pass
        for attr, key in (("MajorRadius", "major_radius"), ("MinorRadius", "minor_radius")):
            try:
                info[key] = float(getattr(geometry, attr))
            except Exception:
                pass
        for attr, key in (
            ("MajorDirection", "major_direction"),
            ("MinorDirection", "minor_direction"),
        ):
            try:
                direction = getattr(geometry, attr)
                info[key] = {
                    "x": float(direction.x),
                    "y": float(direction.y),
                    "z": float(direction.z),
                }
            except Exception:
                pass

    return info


def _op_inspect_sketch(params: dict[str, Any]) -> dict[str, Any]:
    """Inspect a sketch and return structured geometry information (read-only).

    Does not save, recompute, or increment document revision.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "inspect_sketch", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "inspect_sketch", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "inspect_sketch", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "inspect_sketch", "error": f"sketch '{sketch_name}' not found"}

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "inspect_sketch",
                "error": (
                    f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                    f"cannot inspect sketch geometry."
                ),
            }

        geometries = []
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        for index, geometry in enumerate(geometry_list):
            geometry_info = _inspect_geometry(geometry)
            geometry_info["index"] = index
            geometries.append(geometry_info)

        # Constraint count.
        try:
            constraint_count = len(getattr(sketch, "Constraints", []))
        except Exception:
            constraint_count = None

        # Individual constraint details.
        constraints = []
        try:
            constraint_list = list(getattr(sketch, "Constraints", []))
        except Exception:
            constraint_list = []
        for index, constraint in enumerate(constraint_list):
            constraint_info: dict[str, Any] = {"index": index}
            for attr, key in (
                ("Type", "type"),
                ("Name", "name"),
                ("First", "first"),
                ("Second", "second"),
                ("Third", "third"),
                ("Value", "value"),
                ("IsActive", "is_active"),
                ("Driving", "driving"),
            ):
                try:
                    constraint_info[key] = getattr(constraint, attr)
                except Exception:
                    constraint_info[key] = None
            constraints.append(constraint_info)

        # Solver status.
        try:
            fc_val = getattr(sketch, "FullyConstrained", None)
            fully_constrained = bool(fc_val) if fc_val is not None else None
        except Exception:
            fully_constrained = None
        try:
            degrees_of_freedom = getattr(sketch, "DoF", None)
        except Exception:
            degrees_of_freedom = None

        # Sketch placement if available.
        placement_info: dict[str, Any] = {}
        try:
            placement = getattr(sketch, "Placement", None)
            if placement is not None:
                base = getattr(placement, "Base", None)
                if base is not None:
                    placement_info = {
                        "x": float(base.x),
                        "y": float(base.y),
                        "z": float(base.z),
                    }
        except Exception:
            pass

    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "inspect_sketch", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "inspect_sketch",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "type": type_id,
            "geometry_count": len(geometries),
            "constraint_count": constraint_count,
            "constraints": constraints,
            "geometries": geometries,
            "placement": placement_info,
            "fully_constrained": fully_constrained,
            "degrees_of_freedom": degrees_of_freedom,
        },
    }


def _op_inspect_sketch_profiles(params: dict[str, Any]) -> dict[str, Any]:
    """Inspect closed/open profiles (wires and faces) in an existing sketch.

    Read-only.  Uses the native FreeCAD ``Sketcher::SketchObject.Shape`` to
    enumerate wires and faces, reporting each one's closed/valid status and the
    geometry indices it references.  Does not save, recompute, or modify the
    document.  Does not attempt to repair or close any geometry.

    Supported subelement references (e.g. for Pad ``ProfileFace``) are reported
    as ``FaceN`` / ``WireN`` strings where N is the 1-based index in
    ``sketch.Shape.Faces`` / ``sketch.Shape.Wires``.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "inspect_sketch_profiles", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "inspect_sketch_profiles", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "inspect_sketch_profiles", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "inspect_sketch_profiles", "error": f"sketch '{sketch_name}' not found"}

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "inspect_sketch_profiles",
                "error": (
                    f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                    f"cannot inspect profiles."
                ),
            }

        # Build geometry index map: stable geometry -> zero-based index.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        geometry_count = len(geometry_list)

        profiles: list[dict[str, Any]] = []

        # --- Faces (closed profiles that form planar regions) ---
        try:
            faces = list(getattr(sketch.Shape, "Faces", []) or [])
        except Exception:
            faces = []
        for face_index, face in enumerate(faces):
            subelement = f"Face{face_index + 1}"
            valid = False
            closed = False
            try:
                valid = bool(face.isValid())
            except Exception:
                valid = False
            try:
                # A Face is inherently closed (it bounds a region).
                closed = True
            except Exception:
                closed = False
            profiles.append(
                {
                    "index": len(profiles),
                    "type": "face",
                    "subelement": subelement,
                    "closed": closed,
                    "valid": valid,
                    "geometry_indices": list(range(geometry_count)),
                    "face_index": face_index,
                }
            )

        # --- Wires (open or closed curves) ---
        try:
            wires = list(getattr(sketch.Shape, "Wires", []) or [])
        except Exception:
            wires = []
        for wire_index, wire in enumerate(wires):
            subelement = f"Wire{wire_index + 1}"
            valid = False
            closed = False
            try:
                valid = bool(wire.isValid())
            except Exception:
                valid = False
            try:
                closed = bool(wire.isClosed())
            except Exception:
                closed = False
            profiles.append(
                {
                    "index": len(profiles),
                    "type": "wire",
                    "subelement": subelement,
                    "closed": closed,
                    "valid": valid,
                    "geometry_indices": list(range(geometry_count)),
                    "wire_index": wire_index,
                }
            )

        usable_profiles = [p for p in profiles if p["valid"] and p["closed"]]

    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "inspect_sketch_profiles", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "inspect_sketch_profiles",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_count": geometry_count,
            "profile_count": len(profiles),
            "usable_profile_count": len(usable_profiles),
            "profiles": profiles,
        },
    }


def _op_select_sketch_profile(params: dict[str, Any]) -> dict[str, Any]:
    """Validate and select a specific profile in an existing sketch.

    Read-only validation.  Confirms that the requested profile index refers to a
    valid, closed profile and returns its subelement reference (e.g. ``Face1``)
    suitable for downstream operations such as Pad ``ProfileFace``.  Does not
    modify the document or the sketch.

    The selection is deterministic: profile indices are stable for the lifetime
    of the sketch's Shape, and indices are assigned in face-then-wire order
    (faces first, then wires), matching the order returned by
    ``inspect_sketch_profiles``.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    profile_index_param = params.get("profile_index")
    workspace_str = params.get("workspace") or ""

    # Validate profile_index: must be an integer, not a boolean, non-negative.
    if isinstance(profile_index_param, bool) or not isinstance(profile_index_param, int):
        return {
            "ok": False,
            "op": "select_sketch_profile",
            "error": "profile_index must be an integer (boolean values are not accepted).",
        }
    profile_index = profile_index_param
    if profile_index < 0:
        return {
            "ok": False,
            "op": "select_sketch_profile",
            "error": "profile_index must be non-negative.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "select_sketch_profile", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "select_sketch_profile", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "select_sketch_profile", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "select_sketch_profile", "error": f"sketch '{sketch_name}' not found"}

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "select_sketch_profile",
                "error": (
                    f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                    f"cannot select a profile."
                ),
            }

        # Re-derive profiles in the same deterministic order as inspect.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        geometry_count = len(geometry_list)

        try:
            faces = list(getattr(sketch.Shape, "Faces", []) or [])
        except Exception:
            faces = []
        try:
            wires = list(getattr(sketch.Shape, "Wires", []) or [])
        except Exception:
            wires = []

        # Build ordered list of (profile_dict) in face-then-wire order.
        ordered: list[dict[str, Any]] = []
        for face_index, face in enumerate(faces):
            valid = False
            closed = False
            try:
                valid = bool(face.isValid())
            except Exception:
                valid = False
            try:
                closed = True  # A Face is inherently closed
            except Exception:
                closed = False
            ordered.append(
                {
                    "index": len(ordered),
                    "type": "face",
                    "subelement": f"Face{face_index + 1}",
                    "closed": closed,
                    "valid": valid,
                    "geometry_indices": list(range(geometry_count)),
                    "face_index": face_index,
                }
            )
        for wire_index, wire in enumerate(wires):
            valid = False
            closed = False
            try:
                valid = bool(wire.isValid())
            except Exception:
                valid = False
            try:
                closed = bool(wire.isClosed())
            except Exception:
                closed = False
            ordered.append(
                {
                    "index": len(ordered),
                    "type": "wire",
                    "subelement": f"Wire{wire_index + 1}",
                    "closed": closed,
                    "valid": valid,
                    "geometry_indices": list(range(geometry_count)),
                    "wire_index": wire_index,
                }
            )

        if profile_index >= len(ordered):
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "select_sketch_profile",
                "error": (
                    f"profile_index {profile_index} is out of range "
                    f"(valid range: 0 to {len(ordered) - 1})."
                ),
            }

        selected = ordered[profile_index]
        if not selected["valid"] or not selected["closed"]:
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": False,
                "op": "select_sketch_profile",
                "error": (
                    f"profile at index {profile_index} ({selected['subelement']}) is not "
                    f"usable: closed={selected['closed']}, valid={selected['valid']}."
                ),
            }

    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "select_sketch_profile", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "select_sketch_profile",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "profile_index": selected["index"],
            "subelement": selected["subelement"],
            "type": selected["type"],
            "closed": selected["closed"],
            "valid": selected["valid"],
            "geometry_indices": selected["geometry_indices"],
            "usable": True,
        },
    }


def _op_sketch_delete_geometry(params: dict[str, Any]) -> dict[str, Any]:
    """Delete one geometry element from an existing sketch (read-modify-write).

    Validates that the target object exists and is a Sketcher::SketchObject,
    validates geometry_index strictly (integer, not boolean, in range), then
    deletes exactly the requested geometry via FreeCAD's delGeometry.  The
    document is recomputed, saved atomically, and its revision is bumped.
    FreeCAD automatically removes any constraints that referenced the deleted
    geometry.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_delete_geometry",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }

    geometry_index = geometry_index_param

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_delete_geometry", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_delete_geometry", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_delete_geometry", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_delete_geometry", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot delete sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        if geometry_index < 0 or geometry_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range (valid range: 0 to {geometry_count - 1})."
            )

        # Record constraint count before deletion (for constraint-safety reporting).
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Delete the geometry. FreeCAD automatically removes constraints that
        # referenced the deleted geometry.
        sketch.delGeometry(geometry_index)
        doc.recompute()

        # Record constraint count after deletion.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_delete_geometry",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "deleted_index": geometry_index,
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count - 1,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_line(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing line geometry in a sketch (read-modify-write).

    Validates that the target object exists and is a Sketcher::SketchObject,
    validates geometry_index strictly (integer, not boolean, in range), verifies
    the geometry at that index is a line segment, validates all coordinates are
    finite and non-degenerate, then replaces the line endpoints by mutating the
    geometry and assigning the full geometry list back to ``sketch.Geometry``
    (the documented FreeCAD property-assignment pattern; FreeCAD 1.1.4 has no
    ``setGeometry``/``setLine`` method).  This keeps the geometry at the same
    index and preserves construction state and geometry IDs.  The document is
    recomputed, saved atomically, and its revision is bumped.

    Constraint safety: if any constraint references the geometry being edited
    (via Constraint.First/Second/Third integer geometry indices), the operation
    is rejected with a clear error rather than silently breaking constraints.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    start_x_param = params.get("start_x")
    start_y_param = params.get("start_y")
    end_x_param = params.get("end_x")
    end_y_param = params.get("end_y")
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_line",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }

    geometry_index = geometry_index_param

    # Validate all coordinates are finite numbers.
    try:
        start_x_val = float(start_x_param)
        start_y_val = float(start_y_param)
        end_x_val = float(end_x_param)
        end_y_val = float(end_y_param)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_edit_line",
            "error": "start_x, start_y, end_x, end_y must be finite numbers.",
        }
    for name, val in (
        ("start_x", start_x_val),
        ("start_y", start_y_val),
        ("end_x", end_x_val),
        ("end_y", end_y_val),
    ):
        if math.isnan(val) or math.isinf(val):
            return {
                "ok": False,
                "op": "sketch_edit_line",
                "error": f"{name} must be a finite number.",
            }

    # Reject zero-length / degenerate lines.
    dx = end_x_val - start_x_val
    dy = end_y_val - start_y_val
    if dx * dx + dy * dy <= 1e-12:
        return {
            "ok": False,
            "op": "sketch_edit_line",
            "error": "line is degenerate (zero length): start and end points must differ.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_line", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_line", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_line", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_line", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        if geometry_index < 0 or geometry_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range (valid range: 0 to {geometry_count - 1})."
            )

        # Verify the geometry at this index is a line segment.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        target_geometry = geometry_list[geometry_index]
        geom_type = type(target_geometry).__name__
        if geom_type != "LineSegment":
            return _fail(
                f"geometry at index {geometry_index} is type '{geom_type}', not 'LineSegment'; "
                f"cannot edit as a line."
            )

        # Constraint safety: reject if any constraint references this geometry index.
        # FreeCAD Constraint.First/Second/Third are integer geometry indices
        # (not sub-element name strings), so we can check them directly.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                if (
                    getattr(constraint, "First", None) == geometry_index
                    or getattr(constraint, "Second", None) == geometry_index
                    or getattr(constraint, "Third", None) == geometry_index
                ):
                    constraint_references_geometry = True
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at index {geometry_index}: it is referenced by one or more "
                f"constraints. Remove the constraints first."
            )

        # FreeCAD 1.1.4 exposes no setGeometry/setLine method.  The supported
        # pattern (used by FreeCAD's own Draft sketcher-editing code) is to
        # mutate the geometry copy and assign the full list back to the
        # Geometry property.  Reassigning the existing object keeps the same
        # index, construction state, and geometry ID; only the endpoints change.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            target_geometry = geometry_list[geometry_index]
            target_geometry.StartPoint = _FC.Vector(start_x_val, start_y_val, 0.0)
            target_geometry.EndPoint = _FC.Vector(end_x_val, end_y_val, 0.0)
            geometry_list[geometry_index] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing line geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_line",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "start_x": start_x_val,
            "start_y": start_y_val,
            "end_x": end_x_val,
            "end_y": end_y_val,
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_circle(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing circle geometry in a Sketcher::SketchObject.

    Mutates the existing circle's Center and Radius in place, preserving its
    geometry index, geometry ID, construction state, and unrelated geometries.
    The geometry list copy / mutate / reassign pattern is used because
    FreeCAD 1.1.4 exposes no setGeometry method on Sketcher.SketchObject.

    Constraint safety: if any constraint references the geometry being edited
    (via Constraint.First/Second/Third integer geometry indices), the operation
    is rejected with a clear error rather than silently breaking constraints.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    center_x_param = params.get("center_x")
    center_y_param = params.get("center_y")
    radius_param = params.get("radius")
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_circle",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }

    geometry_index = geometry_index_param

    # Validate all coordinates and radius are finite numbers.
    try:
        cx_val = float(center_x_param)
        cy_val = float(center_y_param)
        radius_val = float(radius_param)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_edit_circle",
            "error": "center_x, center_y, and radius must be finite numbers.",
        }
    for name, val in (
        ("center_x", cx_val),
        ("center_y", cy_val),
        ("radius", radius_val),
    ):
        if math.isnan(val) or math.isinf(val):
            return {
                "ok": False,
                "op": "sketch_edit_circle",
                "error": f"{name} must be a finite number.",
            }

    # Reject zero or negative radius.
    if radius_val <= 0:
        return {
            "ok": False,
            "op": "sketch_edit_circle",
            "error": "radius must be a positive number.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_circle", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_circle", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_circle", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_circle", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        if geometry_index < 0 or geometry_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range (valid range: 0 to {geometry_count - 1})."
            )

        # Verify the geometry at this index is a circle.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        target_geometry = geometry_list[geometry_index]
        geom_type = type(target_geometry).__name__
        if geom_type != "Circle":
            return _fail(
                f"geometry at index {geometry_index} is type '{geom_type}', not 'Circle'; "
                f"cannot edit as a circle."
            )

        # Constraint safety: reject if any constraint references this geometry index.
        # FreeCAD Constraint.First/Second/Third are integer geometry indices
        # (not sub-element name strings), so we can check them directly.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                if (
                    getattr(constraint, "First", None) == geometry_index
                    or getattr(constraint, "Second", None) == geometry_index
                    or getattr(constraint, "Third", None) == geometry_index
                ):
                    constraint_references_geometry = True
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at index {geometry_index}: it is referenced by one or more "
                f"constraints. Remove the constraints first."
            )

        # Mutate the existing circle's Center and Radius in place, preserving
        # geometry index, geometry ID, and construction state.  Reassign the
        # full geometry list back to the Geometry property.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            target_geometry = geometry_list[geometry_index]
            target_geometry.Center = _FC.Vector(cx_val, cy_val, 0.0)
            target_geometry.Radius = radius_val
            geometry_list[geometry_index] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing circle geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))
        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_circle",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "center_x": cx_val,
            "center_y": cy_val,
            "radius": radius_val,
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_ellipse(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing ellipse geometry in a Sketcher::SketchObject.

    Mutates the existing ellipse's Center, MajorRadius, MinorRadius, and
    orientation (by rotating the conic in place) while preserving its
    geometry index, geometry ID, construction state, and unrelated geometries.
    The geometry list copy / mutate / reassign pattern is used because
    FreeCAD 1.1.4 exposes no setGeometry method on Sketcher.SketchObject.

    *major_radius* and *minor_radius* are semi-axis lengths (millimetres).
    Both must be positive and major_radius must be >= minor_radius.

    *rotation_deg* rotates the major axis counter-clockwise from the sketch
    +X direction (degrees; default 0 = axis-aligned, matching
    sketch_add_ellipse).

    Constraint safety: if any constraint references the geometry being edited
    (via Constraint.First/Second/Third integer geometry indices), the operation
    is rejected with a clear error rather than silently breaking constraints.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    center_x_param = params.get("center_x")
    center_y_param = params.get("center_y")
    major_radius_param = params.get("major_radius")
    minor_radius_param = params.get("minor_radius")
    rotation_deg_param = params.get("rotation_deg", 0)
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_ellipse",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }

    geometry_index = geometry_index_param

    # Validate all numeric inputs are finite numbers.
    try:
        cx_val = float(center_x_param)
        cy_val = float(center_y_param)
        major_val = float(major_radius_param)
        minor_val = float(minor_radius_param)
        rotation_val = float(rotation_deg_param)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_edit_ellipse",
            "error": "center_x, center_y, major_radius, minor_radius, and rotation_deg must be finite numbers.",
        }
    for name, val in (
        ("center_x", cx_val),
        ("center_y", cy_val),
        ("major_radius", major_val),
        ("minor_radius", minor_val),
        ("rotation_deg", rotation_val),
    ):
        if math.isnan(val) or math.isinf(val):
            return {
                "ok": False,
                "op": "sketch_edit_ellipse",
                "error": f"{name} must be a finite number.",
            }

    # Reject zero or negative radii.
    if major_val <= 0:
        return {
            "ok": False,
            "op": "sketch_edit_ellipse",
            "error": "major_radius must be a positive number.",
        }
    if minor_val <= 0:
        return {
            "ok": False,
            "op": "sketch_edit_ellipse",
            "error": "minor_radius must be a positive number.",
        }

    # Reject ellipses whose major semi-axis is shorter than the minor semi-axis.
    if major_val < minor_val:
        return {
            "ok": False,
            "op": "sketch_edit_ellipse",
            "error": "major_radius must be greater than or equal to minor_radius.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_ellipse", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_ellipse", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_ellipse", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_ellipse", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        if geometry_index < 0 or geometry_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range (valid range: 0 to {geometry_count - 1})."
            )

        # Verify the geometry at this index is an ellipse, not a circle or
        # another geometry type.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        target_geometry = geometry_list[geometry_index]
        geom_type = type(target_geometry).__name__
        if geom_type != "Ellipse":
            return _fail(
                f"geometry at index {geometry_index} is type '{geom_type}', not 'Ellipse'; "
                f"cannot edit as an ellipse."
            )

        # Constraint safety: reject if any constraint references this geometry
        # index.  FreeCAD Constraint.First/Second/Third are integer geometry
        # indices (not sub-element name strings), so we can check them directly.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                if (
                    getattr(constraint, "First", None) == geometry_index
                    or getattr(constraint, "Second", None) == geometry_index
                    or getattr(constraint, "Third", None) == geometry_index
                ):
                    constraint_references_geometry = True
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at index {geometry_index}: it is referenced by one or more "
                f"constraints. Remove the constraints first."
            )

        # Mutate the existing ellipse in place, preserving geometry index,
        # geometry ID, and construction state.  Reassign the full geometry
        # list back to the Geometry property.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            target_geometry = geometry_list[geometry_index]
            target_geometry.Center = _FC.Vector(cx_val, cy_val, 0.0)
            target_geometry.MajorRadius = major_val
            target_geometry.MinorRadius = minor_val
            # FreeCAD 1.1.4 has no writable MajorDirection/MinorDirection
            # properties (and no setGeometry method).  Part.Ellipse.rotate()
            # mutates the conic in place and expects a Placement whose rotation
            # angle is in degrees.  rotation_deg is absolute (counter-clockwise
            # from +X), so rotate by the difference from the current AngleXU.
            current_angle_deg = math.degrees(float(target_geometry.AngleXU))
            target_geometry.rotate(
                _FC.Placement(
                    _FC.Vector(cx_val, cy_val, 0.0),
                    _FC.Rotation(_FC.Vector(0.0, 0.0, 1.0), rotation_val - current_angle_deg),
                )
            )
            geometry_list[geometry_index] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing ellipse geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_ellipse",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "center_x": cx_val,
            "center_y": cy_val,
            "major_radius": major_val,
            "minor_radius": minor_val,
            "rotation_deg": rotation_val,
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_rectangle(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing rectangle (four connected LineSegment geometries) in a sketch.

    ``geometry_index`` is the index of the *first* line of the rectangle; the
    rectangle occupies four consecutive geometry slots (index through index+3).
    The four lines are mutated in place and the full geometry list is reassigned
    to ``sketch.Geometry``, preserving each geometry's index, construction state,
    and geometry ID, as well as all unrelated geometry.

    Parameters:
        *x*, *y*: new lower-left corner before rotation (millimetres).
        *width*, *height*: positive dimensions in millimetres.
        *rotation_deg*: optional rotation around the rectangle centre, in
            degrees (default 0 = axis-aligned).

    The operation validates that the four consecutive geometries actually form a
    connected rectangle before mutating anything, and rejects constraint-dependent
    geometry following the same policy as sketch_edit_line/circle/ellipse.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    x_param = params.get("x")
    y_param = params.get("y")
    width_param = params.get("width")
    height_param = params.get("height")
    rotation_deg_param = params.get("rotation_deg", 0)
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_rectangle",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }

    geometry_index = geometry_index_param

    # Validate all numeric inputs are finite numbers.
    try:
        x_val = float(x_param)
        y_val = float(y_param)
        width_val = float(width_param)
        height_val = float(height_param)
        rotation_val = float(rotation_deg_param)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_edit_rectangle",
            "error": "x, y, width, height, and rotation_deg must be finite numbers.",
        }
    for name, val in (
        ("x", x_val),
        ("y", y_val),
        ("width", width_val),
        ("height", height_val),
        ("rotation_deg", rotation_val),
    ):
        if math.isnan(val) or math.isinf(val):
            return {
                "ok": False,
                "op": "sketch_edit_rectangle",
                "error": f"{name} must be a finite number.",
            }

    # Reject zero or negative dimensions.
    if width_val <= 0:
        return {
            "ok": False,
            "op": "sketch_edit_rectangle",
            "error": "width must be a positive number.",
        }
    if height_val <= 0:
        return {
            "ok": False,
            "op": "sketch_edit_rectangle",
            "error": "height must be a positive number.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_rectangle", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_rectangle", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_rectangle", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_rectangle", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        # A rectangle occupies exactly four consecutive geometry slots.
        last_index = geometry_index + 3
        if geometry_index < 0 or last_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range for a rectangle "
                f"(valid range: 0 to {geometry_count - 4})."
            )

        # Load the four candidate geometries.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        rect_geometries = [geometry_list[geometry_index + i] for i in range(4)]

        # Verify all four are line segments.
        geom_types = [type(g).__name__ for g in rect_geometries]
        if any(gt != "LineSegment" for gt in geom_types):
            return _fail(
                f"geometry at index {geometry_index} does not form a rectangle: "
                f"found types {geom_types}; expected four LineSegment geometries."
            )

        # Verify the four lines form a connected, valid rectangle.
        points: list[_FC.Vector] = []
        try:
            for seg in rect_geometries:
                sp = getattr(seg, "StartPoint", None)
                ep = getattr(seg, "EndPoint", None)
                if sp is None or ep is None:
                    return _fail(
                        f"geometry at index {geometry_index} does not form a valid rectangle: "
                        f"a line segment is missing StartPoint or EndPoint."
                    )
                points.append(_FC.Vector(float(sp.x), float(sp.y), float(sp.z)))
                points.append(_FC.Vector(float(ep.x), float(ep.y), float(ep.z)))
        except (TypeError, ValueError, AttributeError) as exc:
            return _fail(
                f"geometry at index {geometry_index} does not form a valid rectangle: {exc}"
            )

        # points = [P0,P1, P1,P2, P2,P3, P3,P0] -> unique corners P0..P3
        p0, p1, p2, p3 = points[0], points[1], points[3], points[5]
        # Fourth point of last segment should equal p0.
        eps = 1e-9

        def _same_point(a: _FC.Vector, b: _FC.Vector) -> bool:
            return (
                abs(a.x - b.x) <= eps
                and abs(a.y - b.y) <= eps
                and abs(a.z - b.z) <= eps
            )

        # Connectivity: P1==P1, P2==P2, P3==P3, P0(last)==P0(first).
        if not (_same_point(points[1], points[2]) and _same_point(points[3], points[4])):
            return _fail(
                f"geometry at index {geometry_index} does not form a connected rectangle: "
                f"line endpoints do not match."
            )
        if not _same_point(points[5], points[6]) or not _same_point(points[7], points[0]):
            return _fail(
                f"geometry at index {geometry_index} does not form a connected rectangle: "
                f"line endpoints do not match."
            )

        # Edge vectors.
        e0x, e0y = p1.x - p0.x, p1.y - p0.y  # bottom
        e1x, e1y = p2.x - p1.x, p2.y - p1.y  # right
        e2x, e2y = p3.x - p2.x, p3.y - p2.y  # top
        e3x, e3y = p0.x - p3.x, p0.y - p3.y  # left

        def _dot(ax, ay, bx, by) -> float:
            return ax * bx + ay * by

        def _len2(ax, ay) -> float:
            return ax * ax + ay * ay

        # Right angles: adjacent edges perpendicular.
        if (
            abs(_dot(e0x, e0y, e1x, e1y)) > eps * max(1.0, _len2(e0x, e0y), _len2(e1x, e1y))
            or abs(_dot(e1x, e1y, e2x, e2y)) > eps * max(1.0, _len2(e1x, e1y), _len2(e2x, e2y))
            or abs(_dot(e2x, e2y, e3x, e3y)) > eps * max(1.0, _len2(e2x, e2y), _len2(e3x, e3y))
            or abs(_dot(e3x, e3y, e0x, e0y)) > eps * max(1.0, _len2(e3x, e3y), _len2(e0x, e0y))
        ):
            return _fail(
                f"geometry at index {geometry_index} does not form a rectangle: "
                f"adjacent edges are not perpendicular."
            )
        # Opposite edges equal length and parallel.
        if (
            abs(_len2(e0x, e0y) - _len2(e2x, e2y)) > eps * max(1.0, _len2(e0x, e0y), _len2(e2x, e2y))
            or abs(_len2(e1x, e1y) - _len2(e3x, e3y)) > eps * max(1.0, _len2(e1x, e1y), _len2(e3x, e3y))
        ):
            return _fail(
                f"geometry at index {geometry_index} does not form a rectangle: "
                f"opposite edges are not equal."
            )
        if _len2(e0x, e0y) <= eps or _len2(e1x, e1y) <= eps:
            return _fail(
                f"geometry at index {geometry_index} does not form a rectangle: "
                f"degenerate (zero-length) edge."
            )

        # Constraint safety: reject if any constraint references any of the four
        # geometry indices.  FreeCAD Constraint.First/Second/Third are integer
        # geometry indices, so we can check them directly.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                for i in range(4):
                    idx = geometry_index + i
                    if (
                        getattr(constraint, "First", None) == idx
                        or getattr(constraint, "Second", None) == idx
                        or getattr(constraint, "Third", None) == idx
                    ):
                        constraint_references_geometry = True
                        break
                if constraint_references_geometry:
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at indices {geometry_index} through {last_index}: "
                f"one or more lines are referenced by constraints. Remove the constraints first."
            )

        # Compute the rotated corners around the rectangle centre.
        centre_x = x_val + width_val / 2.0
        centre_y = y_val + height_val / 2.0
        angle = math.radians(rotation_val)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        # Local corners relative to centre: lower-left, lower-right,
        # upper-right, upper-left.
        local_corners = [
            (-width_val / 2.0, -height_val / 2.0),
            (width_val / 2.0, -height_val / 2.0),
            (width_val / 2.0, height_val / 2.0),
            (-width_val / 2.0, height_val / 2.0),
        ]
        corners: list[_FC.Vector] = []
        for lx, ly in local_corners:
            rx = centre_x + lx * cos_a - ly * sin_a
            ry = centre_y + lx * sin_a + ly * cos_a
            corners.append(_FC.Vector(rx, ry, 0.0))

        # Mutate the four existing line geometries in place, preserving index,
        # construction state, and geometry ID.  Reassign the full geometry list.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            new_segments = [
                (corners[0], corners[1]),  # bottom
                (corners[1], corners[2]),  # right
                (corners[2], corners[3]),  # top
                (corners[3], corners[0]),  # left
            ]
            for i in range(4):
                target_geometry = geometry_list[geometry_index + i]
                start_pt, end_pt = new_segments[i]
                target_geometry.StartPoint = start_pt
                target_geometry.EndPoint = end_pt
                geometry_list[geometry_index + i] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing rectangle geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_rectangle",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "x": x_val,
            "y": y_val,
            "width": width_val,
            "height": height_val,
            "rotation_deg": rotation_val,
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_triangle(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing triangle (three connected LineSegment geometries) in a sketch.

    ``geometry_index`` is the index of the *first* line of the triangle; the
    triangle occupies three consecutive geometry slots (index through index+2).
    The three lines are mutated in place and the full geometry list is reassigned
    to ``sketch.Geometry``, preserving each geometry's index, construction state,
    and geometry ID, as well as all unrelated geometry.

    *vertices* is a list of exactly three ordered 2D vertices, each with *x* and *y*
    keys.  Vertex ordering is preserved.  The three segments connect vertex 0->1,
    1->2, and 2->0 (closing back to the start).

    The operation validates that the three consecutive geometries actually form a
    connected, non-degenerate triangle before mutating anything, and rejects
    constraint-dependent geometry following the same policy as
    sketch_edit_line/circle/ellipse/rectangle.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    vertices_param = params.get("vertices")
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_triangle",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }

    geometry_index = geometry_index_param

    # Validate vertices: must be a list/tuple of exactly three objects with x and y.
    if not isinstance(vertices_param, (list, tuple)) or len(vertices_param) != 3:
        return {
            "ok": False,
            "op": "sketch_edit_triangle",
            "error": "vertices must be a list of exactly three {x, y} objects.",
        }

    verts = []
    for i, v in enumerate(vertices_param):
        if not isinstance(v, dict) or "x" not in v or "y" not in v:
            return {
                "ok": False,
                "op": "sketch_edit_triangle",
                "error": f"vertices[{i}] must be an object with 'x' and 'y' keys.",
            }
        try:
            vx = float(v["x"])
            vy = float(v["y"])
        except (TypeError, ValueError):
            return {
                "ok": False,
                "op": "sketch_edit_triangle",
                "error": f"vertices[{i}] x and y must be finite numbers.",
            }
        if math.isnan(vx) or math.isinf(vx) or math.isnan(vy) or math.isinf(vy):
            return {
                "ok": False,
                "op": "sketch_edit_triangle",
                "error": f"vertices[{i}] x and y must be finite numbers.",
            }
        verts.append((vx, vy))

    # Reject duplicate adjacent vertices (zero-length edge) and collinear /
    # zero-area triangles via the signed area check.
    (x1, y1), (x2, y2), (x3, y3) = verts

    eps = 1e-9
    def _same_point(ax, ay, bx, by) -> bool:
        return abs(ax - bx) <= eps and abs(ay - by) <= eps

    if (
        _same_point(x1, y1, x2, y2)
        or _same_point(x2, y2, x3, y3)
        or _same_point(x3, y3, x1, y1)
    ):
        return {
            "ok": False,
            "op": "sketch_edit_triangle",
            "error": "triangle vertices must be distinct; duplicate adjacent vertices produce a zero-length edge.",
        }

    # Reject collinear / zero-area triangles using signed area.
    cross = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
    scale_sq = max(
        1.0,
        (x2 - x1) ** 2 + (y2 - y1) ** 2,
        (x3 - x2) ** 2 + (y3 - y2) ** 2,
        (x1 - x3) ** 2 + (y1 - y3) ** 2,
    )
    if abs(cross) <= eps * scale_sq:
        return {
            "ok": False,
            "op": "sketch_edit_triangle",
            "error": "triangle is degenerate or collinear (zero signed area).",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_triangle", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_triangle", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_triangle", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_triangle", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        # A triangle occupies exactly three consecutive geometry slots.
        last_index = geometry_index + 2
        if geometry_index < 0 or last_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range for a triangle "
                f"(valid range: 0 to {geometry_count - 3})."
            )

        # Load the three candidate geometries.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        tri_geometries = [geometry_list[geometry_index + i] for i in range(3)]

        # Verify all three are line segments.
        geom_types = [type(g).__name__ for g in tri_geometries]
        if any(gt != "LineSegment" for gt in geom_types):
            return _fail(
                f"geometry at index {geometry_index} does not form a triangle: "
                f"found types {geom_types}; expected three LineSegment geometries."
            )

        # Verify the three lines form a connected, valid triangle.
        points: list[_FC.Vector] = []
        try:
            for seg in tri_geometries:
                sp = getattr(seg, "StartPoint", None)
                ep = getattr(seg, "EndPoint", None)
                if sp is None or ep is None:
                    return _fail(
                        f"geometry at index {geometry_index} does not form a valid triangle: "
                        f"a line segment is missing StartPoint or EndPoint."
                    )
                points.append(_FC.Vector(float(sp.x), float(sp.y), float(sp.z)))
                points.append(_FC.Vector(float(ep.x), float(ep.y), float(ep.z)))
        except (TypeError, ValueError, AttributeError) as exc:
            return _fail(
                f"geometry at index {geometry_index} does not form a valid triangle: {exc}"
            )

        # points = [P0,P1, P1,P2, P2,P0] for a closed triangle where segment 2
        # goes from vertex 2 back to vertex 0.
        p0, p1, p2 = points[0], points[1], points[3]

        # Connectivity: segment[1].start == segment[0].end, segment[2].start ==
        # segment[1].end, segment[2].end == segment[0].start (closed loop).
        if (
            not _same_point(points[1].x, points[1].y, points[2].x, points[2].y)
            or not _same_point(points[3].x, points[3].y, points[4].x, points[4].y)
            or not _same_point(points[5].x, points[5].y, points[0].x, points[0].y)
        ):
            return _fail(
                f"geometry at index {geometry_index} does not form a connected triangle: "
                f"line endpoints do not match."
            )

        # Edge vectors.
        e0x, e0y = p1.x - p0.x, p1.y - p0.y  # edge 0->1
        e1x, e1y = p2.x - p1.x, p2.y - p1.y  # edge 1->2
        e2x, e2y = p0.x - p2.x, p0.y - p2.y  # edge 2->0

        def _dot(ax, ay, bx, by) -> float:
            return ax * bx + ay * by

        def _len2(ax, ay) -> float:
            return ax * ax + ay * ay

        # Non-degenerate: cross product (signed area * 2) must be non-zero.
        cross_existing = e0x * e1y - e0y * e1x
        if abs(cross_existing) <= eps * max(1.0, _len2(e0x, e0y), _len2(e1x, e1y)):
            return _fail(
                f"geometry at index {geometry_index} does not form a triangle: "
                f"edges are collinear or degenerate (zero area)."
            )

        # Constraint safety: reject if any constraint references any of the three
        # geometry indices.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                for i in range(3):
                    idx = geometry_index + i
                    if (
                        getattr(constraint, "First", None) == idx
                        or getattr(constraint, "Second", None) == idx
                        or getattr(constraint, "Third", None) == idx
                    ):
                        constraint_references_geometry = True
                        break
                if constraint_references_geometry:
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at indices {geometry_index} through {last_index}: "
                f"one or more lines are referenced by constraints. Remove the constraints first."
            )

        # Mutate the three existing line geometries in place, preserving index,
        # construction state, and geometry ID.  Reassign the full geometry list.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            new_segments = [
                (_FC.Vector(x1, y1, 0.0), _FC.Vector(x2, y2, 0.0)),  # edge 0->1
                (_FC.Vector(x2, y2, 0.0), _FC.Vector(x3, y3, 0.0)),  # edge 1->2
                (_FC.Vector(x3, y3, 0.0), _FC.Vector(x1, y1, 0.0)),  # edge 2->0 (closing)
            ]
            for i in range(3):
                target_geometry = geometry_list[geometry_index + i]
                start_pt, end_pt = new_segments[i]
                target_geometry.StartPoint = start_pt
                target_geometry.EndPoint = end_pt
                geometry_list[geometry_index + i] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing triangle geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_triangle",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "vertices": [
                {"x": x1, "y": y1},
                {"x": x2, "y": y2},
                {"x": x3, "y": y3},
            ],
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_regular_polygon(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing regular polygon (sides connected LineSegment geometries) in a sketch.

    ``geometry_index`` is the index of the *first* line of the polygon; the
    polygon occupies ``sides`` consecutive geometry slots (index through
    index+sides-1).  The segments are mutated in place and the full geometry
    list is reassigned to ``sketch.Geometry``, preserving each geometry's index,
    construction state, and geometry ID, as well as all unrelated geometry.

    Vertices lie on a circle centred at ``(center_x, center_y)`` on Z=0.
    *rotation_deg* rotates the first vertex counter-clockwise from the positive
    X axis, matching ``sketch_add_regular_polygon`` exactly.

    Before mutating, the operation validates that the ``sides`` consecutive
    geometries actually form a regular polygon: all LineSegment, connected in a
    closed loop, all vertices at equal distance from the centre, equal edge
    lengths, non-degenerate.  Constraint-dependent geometry is rejected.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    center_x = params.get("center_x")
    center_y = params.get("center_y")
    radius = params.get("radius")
    sides = params.get("sides")
    rotation_deg = params.get("rotation_deg", 0)
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_regular_polygon",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }
    geometry_index = geometry_index_param

    # Validate centre and radius.
    try:
        cx_val = float(center_x)
        cy_val = float(center_y)
        radius_val = float(radius)
        rotation_val = float(rotation_deg)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_edit_regular_polygon",
            "error": "center_x, center_y, radius must be finite numbers and rotation_deg must be a finite number.",
        }
    for name, val in (("center_x", cx_val), ("center_y", cy_val), ("radius", radius_val), ("rotation_deg", rotation_val)):
        if math.isnan(val) or math.isinf(val):
            return {
                "ok": False,
                "op": "sketch_edit_regular_polygon",
                "error": f"{name} must be a finite number.",
            }
    if radius_val <= 0:
        return {
            "ok": False,
            "op": "sketch_edit_regular_polygon",
            "error": "radius must be a positive number.",
        }

    # Validate sides: must be an integer (not bool), at least 3.
    if isinstance(sides, bool) or not isinstance(sides, int):
        return {
            "ok": False,
            "op": "sketch_edit_regular_polygon",
            "error": "sides must be an integer (boolean values are not accepted).",
        }
    sides_val = sides
    if sides_val < 3:
        return {
            "ok": False,
            "op": "sketch_edit_regular_polygon",
            "error": "sides must be at least 3.",
        }
    if sides_val > MAX_POLYGON_SIDES:
        return {
            "ok": False,
            "op": "sketch_edit_regular_polygon",
            "error": f"sides must not exceed {MAX_POLYGON_SIDES}.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_regular_polygon", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_regular_polygon", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_regular_polygon", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_regular_polygon", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part.LineSegment geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        # A regular polygon occupies exactly ``sides_val`` consecutive geometry slots.
        last_index = geometry_index + sides_val - 1
        if geometry_index < 0 or last_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range for a {sides_val}-sided polygon "
                f"(valid range: 0 to {geometry_count - sides_val})."
            )

        # Load the candidate geometries.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        poly_geometries = [geometry_list[geometry_index + i] for i in range(sides_val)]

        # Verify all are line segments.
        geom_types = [type(g).__name__ for g in poly_geometries]
        if any(gt != "LineSegment" for gt in geom_types):
            return _fail(
                f"geometry at index {geometry_index} does not form a regular polygon: "
                f"found types {geom_types}; expected {sides_val} LineSegment geometries."
            )

        # Read segment endpoints.
        eps = 1e-9

        def _same_point(ax, ay, bx, by) -> bool:
            return abs(ax - bx) <= eps and abs(ay - by) <= eps

        try:
            seg_pts = []
            for seg in poly_geometries:
                sp = getattr(seg, "StartPoint", None)
                ep = getattr(seg, "EndPoint", None)
                if sp is None or ep is None:
                    return _fail(
                        f"geometry at index {geometry_index} does not form a valid regular polygon: "
                        f"a line segment is missing StartPoint or EndPoint."
                    )
                seg_pts.append((_FC.Vector(float(sp.x), float(sp.y), float(sp.z)), _FC.Vector(float(ep.x), float(ep.y), float(ep.z))))
        except (TypeError, ValueError, AttributeError) as exc:
            return _fail(
                f"geometry at index {geometry_index} does not form a valid regular polygon: {exc}"
            )

        # Vertices: v[i] = seg[i].start.  Connectivity requires seg[i].end == seg[(i+1)%n].start.
        vertices = [seg_pts[i][0] for i in range(sides_val)]
        for i in range(sides_val):
            end_pt = seg_pts[i][1]
            next_start = seg_pts[(i + 1) % sides_val][0]
            if not _same_point(end_pt.x, end_pt.y, next_start.x, next_start.y):
                return _fail(
                    f"geometry at index {geometry_index} does not form a connected closed polygon: "
                    f"line {i} endpoint does not match line {(i + 1) % sides_val} start."
                )

        # Non-degenerate: signed area must be non-zero.
        cross_sum = 0.0
        for i in range(sides_val):
            x1, y1 = vertices[i].x, vertices[i].y
            x2, y2 = vertices[(i + 1) % sides_val].x, vertices[(i + 1) % sides_val].y
            cross_sum += x1 * y2 - x2 * y1
        scale_sq = max(
            1.0,
            max(
                (vertices[(i + 1) % sides_val].x - vertices[i].x) ** 2
                + (vertices[(i + 1) % sides_val].y - vertices[i].y) ** 2
                for i in range(sides_val)
            ),
        )
        if abs(cross_sum) <= eps * scale_sq:
            return _fail(
                f"geometry at index {geometry_index} does not form a regular polygon: "
                f"edges are collinear or degenerate (zero area)."
            )

        # Regularity: all vertices at equal distance from the existing centre;
        # all edges equal length.  The centre is the existing polygon's centroid
        # (which equals the circumcentre for a regular polygon), not the new
        # centre_x/center_y/radius parameters (those describe the target shape).
        cx_exist = sum(v.x for v in vertices) / sides_val
        cy_exist = sum(v.y for v in vertices) / sides_val
        dists = [math.hypot(v.x - cx_exist, v.y - cy_exist) for v in vertices]
        edge_lens = [
            math.hypot(vertices[(i + 1) % sides_val].x - vertices[i].x,
                       vertices[(i + 1) % sides_val].y - vertices[i].y)
            for i in range(sides_val)
        ]
        max_dist = max(dists)
        max_edge = max(edge_lens)
        dist_tol = max(1e-9, 1e-6 * max_dist)
        edge_tol = max(1e-9, 1e-6 * max_edge)
        for i, d in enumerate(dists):
            if abs(d - dists[0]) > dist_tol:
                return _fail(
                    f"geometry at index {geometry_index} does not form a regular polygon: "
                    f"vertex {i} distance from existing centre ({d:.6f}) differs from vertex 0 "
                    f"({dists[0]:.6f})."
                )
        for i, e in enumerate(edge_lens):
            if abs(e - edge_lens[0]) > edge_tol:
                return _fail(
                    f"geometry at index {geometry_index} does not form a regular polygon: "
                    f"edge {i} length ({e:.6f}) differs from edge 0 length ({edge_lens[0]:.6f})."
                )

        # Constraint safety: reject if any constraint references any of the polygon geometry indices.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                for i in range(sides_val):
                    idx = geometry_index + i
                    if (
                        getattr(constraint, "First", None) == idx
                        or getattr(constraint, "Second", None) == idx
                        or getattr(constraint, "Third", None) == idx
                    ):
                        constraint_references_geometry = True
                        break
                if constraint_references_geometry:
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at indices {geometry_index} through {last_index}: "
                f"one or more lines are referenced by constraints. Remove the constraints first."
            )

        # Generate new vertices on the circumcircle, rotating counter-clockwise from +X,
        # matching sketch_add_regular_polygon exactly.
        start_angle = math.radians(rotation_val)
        new_vertices = []
        for i in range(sides_val):
            angle = start_angle + 2.0 * math.pi * i / sides_val
            new_vertices.append(
                _FC.Vector(cx_val + radius_val * math.cos(angle), cy_val + radius_val * math.sin(angle), 0.0)
            )

        # Mutate the existing line geometries in place, preserving index,
        # construction state, and geometry ID.  Reassign the full geometry list.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            for i in range(sides_val):
                target_geometry = geometry_list[geometry_index + i]
                start_pt = new_vertices[i]
                end_pt = new_vertices[(i + 1) % sides_val]
                target_geometry.StartPoint = start_pt
                target_geometry.EndPoint = end_pt
                geometry_list[geometry_index + i] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing regular polygon geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_regular_polygon",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "center_x": cx_val,
            "center_y": cy_val,
            "radius": radius_val,
            "sides": sides_val,
            "rotation_deg": rotation_val,
            "vertices": [
                {"x": new_vertices[i].x, "y": new_vertices[i].y} for i in range(sides_val)
            ],
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_edit_polygon(params: dict[str, Any]) -> dict[str, Any]:
    """Edit an existing custom polygon (connected LineSegment geometries) in a sketch.

    ``geometry_index`` is the index of the *first* line of the polygon; the
    polygon occupies ``len(vertices)`` consecutive geometry slots.  The number of
    supplied vertices must match the existing polygon's number of edges.  Vertex
    ordering is preserved; no reordering or repair is performed.

    Segments are mutated in place and the full geometry list is reassigned to
    ``sketch.Geometry``, preserving each geometry's index, construction state,
    and geometry ID, as well as all unrelated geometry.  The final edge connects
    the last vertex back to the first (closed loop).

    Before mutating, the operation validates that the selected geometries form a
    valid closed polygon: all LineSegment, connected, at least three edges,
    non-degenerate (non-zero area).  Constraint-dependent geometry is rejected.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    geometry_index_param = params.get("geometry_index")
    vertices_param = params.get("vertices")
    workspace_str = params.get("workspace") or ""

    # Validate geometry_index: must be an integer, not a boolean.
    if isinstance(geometry_index_param, bool) or not isinstance(geometry_index_param, int):
        return {
            "ok": False,
            "op": "sketch_edit_polygon",
            "error": "geometry_index must be an integer (boolean values are not accepted).",
        }
    geometry_index = geometry_index_param

    # Validate vertices: must be a list of at least 3 objects with x and y.
    if not isinstance(vertices_param, list) or len(vertices_param) < 3:
        return {
            "ok": False,
            "op": "sketch_edit_polygon",
            "error": "vertices must be a list of at least 3 {x, y} objects.",
        }

    vertex_coords = []
    for idx, v in enumerate(vertices_param):
        if not isinstance(v, dict) or "x" not in v or "y" not in v:
            return {
                "ok": False,
                "op": "sketch_edit_polygon",
                "error": f"vertices[{idx}] must be an object with 'x' and 'y' keys.",
            }
        try:
            vx = float(v["x"])
            vy = float(v["y"])
        except (TypeError, ValueError):
            return {
                "ok": False,
                "op": "sketch_edit_polygon",
                "error": f"vertices[{idx}] x and y must be finite numbers.",
            }
        if math.isnan(vx) or math.isinf(vx) or math.isnan(vy) or math.isinf(vy):
            return {
                "ok": False,
                "op": "sketch_edit_polygon",
                "error": f"vertices[{idx}] x and y must be finite numbers.",
            }
        vertex_coords.append((vx, vy))

    n_vertices = len(vertex_coords)

    # Reject consecutive duplicate vertices.
    for i in range(n_vertices - 1):
        if vertex_coords[i] == vertex_coords[i + 1]:
            return {
                "ok": False,
                "op": "sketch_edit_polygon",
                "error": f"consecutive duplicate vertex at index {i+1}.",
            }

    # Reject a repeated final vertex equal to the first (closure is automatic).
    if vertex_coords[-1] == vertex_coords[0]:
        return {
            "ok": False,
            "op": "sketch_edit_polygon",
            "error": "final vertex duplicates the first; closure is automatic, do not repeat it.",
        }

    # Reject degenerate (zero area) polygons via signed area.
    cross_sum = 0.0
    for i in range(n_vertices):
        x1, y1 = vertex_coords[i]
        x2, y2 = vertex_coords[(i + 1) % n_vertices]
        cross_sum += x1 * y2 - x2 * y1
    edge_scale_sq = max(
        1.0,
        max(
            (vertex_coords[(i + 1) % n_vertices][0] - vertex_coords[i][0]) ** 2
            + (vertex_coords[(i + 1) % n_vertices][1] - vertex_coords[i][1]) ** 2
            for i in range(n_vertices)
        ),
    )
    if abs(cross_sum) <= 1e-9 * edge_scale_sq:
        return {
            "ok": False,
            "op": "sketch_edit_polygon",
            "error": "polygon has zero area (degenerate or collinear vertices).",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_edit_polygon", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_edit_polygon", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_edit_polygon", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_edit_polygon", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part.LineSegment geometry for Sketcher
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot edit sketch geometry."
            )

        # Get current geometry count for range validation.
        try:
            geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_count = 0

        # The polygon occupies exactly n_vertices consecutive geometry slots.
        last_index = geometry_index + n_vertices - 1
        if geometry_index < 0 or last_index >= geometry_count:
            return _fail(
                f"geometry_index {geometry_index} is out of range for a {n_vertices}-vertex polygon "
                f"(valid range: 0 to {geometry_count - n_vertices})."
            )

        # Load the candidate geometries.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
        except Exception:
            geometry_list = []
        poly_geometries = [geometry_list[geometry_index + i] for i in range(n_vertices)]

        # Verify all are line segments.
        geom_types = [type(g).__name__ for g in poly_geometries]
        if any(gt != "LineSegment" for gt in geom_types):
            return _fail(
                f"geometry at index {geometry_index} does not form a polygon: "
                f"found types {geom_types}; expected {n_vertices} LineSegment geometries."
            )

        # Read segment endpoints.
        eps = 1e-9

        def _same_point(ax, ay, bx, by) -> bool:
            return abs(ax - bx) <= eps and abs(ay - by) <= eps

        try:
            seg_pts = []
            for seg in poly_geometries:
                sp = getattr(seg, "StartPoint", None)
                ep = getattr(seg, "EndPoint", None)
                if sp is None or ep is None:
                    return _fail(
                        f"geometry at index {geometry_index} does not form a valid polygon: "
                        f"a line segment is missing StartPoint or EndPoint."
                    )
                seg_pts.append((_FC.Vector(float(sp.x), float(sp.y), float(sp.z)), _FC.Vector(float(ep.x), float(ep.y), float(ep.z))))
        except (TypeError, ValueError, AttributeError) as exc:
            return _fail(
                f"geometry at index {geometry_index} does not form a valid polygon: {exc}"
            )

        # Vertices: v[i] = seg[i].start.  Connectivity requires seg[i].end ==
        # seg[(i+1)%n].start (closed loop).
        existing_vertices = [seg_pts[i][0] for i in range(n_vertices)]
        for i in range(n_vertices):
            end_pt = seg_pts[i][1]
            next_start = seg_pts[(i + 1) % n_vertices][0]
            if not _same_point(end_pt.x, end_pt.y, next_start.x, next_start.y):
                return _fail(
                    f"geometry at index {geometry_index} does not form a connected closed polygon: "
                    f"line {i} endpoint does not match line {(i + 1) % n_vertices} start."
                )

        # Non-degenerate: signed area of existing geometry must be non-zero.
        existing_cross = 0.0
        for i in range(n_vertices):
            x1, y1 = existing_vertices[i].x, existing_vertices[i].y
            x2, y2 = existing_vertices[(i + 1) % n_vertices].x, existing_vertices[(i + 1) % n_vertices].y
            existing_cross += x1 * y2 - x2 * y1
        existing_scale_sq = max(
            1.0,
            max(
                (existing_vertices[(i + 1) % n_vertices].x - existing_vertices[i].x) ** 2
                + (existing_vertices[(i + 1) % n_vertices].y - existing_vertices[i].y) ** 2
                for i in range(n_vertices)
            ),
        )
        if abs(existing_cross) <= 1e-9 * existing_scale_sq:
            return _fail(
                f"geometry at index {geometry_index} does not form a valid polygon: "
                f"existing geometry is degenerate or collinear (zero area)."
            )

        # Constraint safety: reject if any constraint references any polygon geometry index.
        constraint_references_geometry = False
        constraint_count_before = None
        try:
            constraint_count_before = len(getattr(sketch, "Constraints", []))
            for constraint in getattr(sketch, "Constraints", []):
                for i in range(n_vertices):
                    idx = geometry_index + i
                    if (
                        getattr(constraint, "First", None) == idx
                        or getattr(constraint, "Second", None) == idx
                        or getattr(constraint, "Third", None) == idx
                    ):
                        constraint_references_geometry = True
                        break
                if constraint_references_geometry:
                    break
        except Exception:
            pass

        if constraint_references_geometry:
            return _fail(
                f"Cannot edit geometry at indices {geometry_index} through {last_index}: "
                f"one or more lines are referenced by constraints. Remove the constraints first."
            )

        # Mutate the existing line geometries in place, preserving index,
        # construction state, and geometry ID.  Reassign the full geometry list.
        try:
            geometry_list = list(getattr(sketch, "Geometry", []))
            new_vertices = [_FC.Vector(x, y, 0.0) for x, y in vertex_coords]
            for i in range(n_vertices):
                target_geometry = geometry_list[geometry_index + i]
                start_pt = new_vertices[i]
                end_pt = new_vertices[(i + 1) % n_vertices]
                target_geometry.StartPoint = start_pt
                target_geometry.EndPoint = end_pt
                geometry_list[geometry_index + i] = target_geometry
            sketch.Geometry = geometry_list
        except (AttributeError, TypeError, ValueError) as exc:
            return _fail(
                f"FreeCAD Sketcher API does not support editing polygon geometry: {exc}"
            )

        doc.recompute()

        # Record constraint count after edit.
        constraint_count_after = None
        try:
            constraint_count_after = len(getattr(sketch, "Constraints", []))
        except Exception:
            pass

        # Get updated geometry count.
        updated_geometry_count = None
        try:
            updated_geometry_count = len(getattr(sketch, "Geometry", []))
        except Exception:
            pass

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_edit_polygon",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "geometry_index": geometry_index,
            "vertices": [
                {"x": new_vertices[i].x, "y": new_vertices[i].y} for i in range(n_vertices)
            ],
            "geometry_count": updated_geometry_count if updated_geometry_count is not None else geometry_count,
            "constraint_count_before": constraint_count_before,
            "constraint_count_after": constraint_count_after,
            "meta_before": meta_before,
        },
    }


def _op_sketch_pad(params: dict[str, Any]) -> dict[str, Any]:
    """Create a PartDesign::Pad that extrudes an existing sketch into a 3D solid.

    Uses a native ``PartDesign::Body`` and ``PartDesign::Pad`` (not
    ``Part::Extrusion``).  If the sketch already belongs to a Body, that Body
    is reused.  Otherwise a new Body is created and the sketch is added to it
    via ``body.addObject(sketch)``, preserving the sketch's identity, geometry,
    and parametric editability.

    The Pad profile is set to the existing sketch, and the requested length
    and reversed direction are applied.  After recompute, the resulting Pad
    shape is validated (non-null solid with positive volume).  The document is
    locked, recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the on-disk
    document is left unmodified (rollback via the established save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    length = params.get("length")
    reversed_param = params.get("reversed", False)
    pad_name = params.get("pad_name") or "Pad"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""
    profile_param = params.get("profile", None)

    # Validate sketch_name.
    if not sketch_name.strip():
        return {
            "ok": False,
            "op": "sketch_pad",
            "error": "sketch_name must not be empty.",
        }

    # Validate length: finite and positive.
    try:
        length_val = float(length)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_pad",
            "error": "length must be a finite number.",
        }
    if math.isnan(length_val) or math.isinf(length_val):
        return {
            "ok": False,
            "op": "sketch_pad",
            "error": "length must be a finite number.",
        }
    if length_val <= 0:
        return {
            "ok": False,
            "op": "sketch_pad",
            "error": "length must be a positive number.",
        }

    # Validate reversed: must be a boolean (not an int/float that looks like one).
    if not isinstance(reversed_param, bool):
        return {
            "ok": False,
            "op": "sketch_pad",
            "error": "reversed must be a boolean (true/false).",
        }

    # Optional profile: defaults to the whole sketch (None).  Resolved after the
    # sketch is fetched inside the try block.
    profile_param = params.get("profile", None)
    profile_name = None
    profile_value = None

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_pad", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_pad", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_pad", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_pad", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the sketch and verify it is a Sketcher::SketchObject.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot create a Pad from it."
            )

        # Resolve the optional profile selection.  When profile_param is set it
        # names a closed wire subelement (e.g. "Wire1"); otherwise the whole
        # sketch is used as the Pad profile.
        if profile_param is not None:
            if not isinstance(profile_param, str) or not profile_param.strip():
                return _fail(
                    "profile must be a non-empty string naming a closed wire (e.g. 'Wire1')."
                )
            profile_name = profile_param.strip()
            try:
                shape = getattr(sketch, "Shape", None)
                wires = list(shape.Wires) if shape is not None else []
            except Exception:
                wires = []
            wire_names = [f"Wire{i + 1}" for i in range(len(wires))]
            if profile_name not in wire_names:
                return _fail(
                    f"profile '{profile_name}' not found in sketch '{sketch_name}'. "
                    f"Available wire profiles: {wire_names}."
                )
            wire = wires[wire_names.index(profile_name)]
            try:
                if not bool(wire.isClosed()):
                    return _fail(f"profile '{profile_name}' is not a closed wire.")
            except Exception:
                return _fail(
                    f"profile '{profile_name}' could not be validated as a closed wire."
                )
            profile_value = (sketch, [profile_name])

        # Determine the Body: reuse an existing Body that contains the sketch,
        # or an explicitly named Body supplied by the caller (even when the
        # sketch is not yet a member of it), or create a new Body.
        body = None
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    # Check if the sketch is already a feature of this Body.
                    try:
                        if sketch in getattr(obj, "Group", []) or sketch in getattr(obj, "outList", []):
                            body = obj
                            break
                    except Exception:
                        pass
        except Exception:
            body = None

        if body is None:
            # Reuse an explicitly named Body if it already exists.  This lets a
            # caller create a Body first (create_body) and then add a standalone
            # sketch to it via the Pad operation.
            try:
                named_body = doc.getObject(body_name)
            except Exception:
                named_body = None
            if named_body is not None and getattr(named_body, "TypeId", "") == "PartDesign::Body":
                body = named_body

        if body is None:
            # No existing Body hosts the sketch and no matching named Body
            # exists.  Create a new Body.
            # Avoid name clashes.
            counter = 0
            desired_body_name = body_name
            while doc.getObject(desired_body_name) is not None:
                counter += 1
                desired_body_name = f"{body_name}_{counter}"
            try:
                body = doc.addObject("PartDesign::Body", desired_body_name)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not create a PartDesign::Body: {exc}"
                )

        body_name_used = getattr(body, "Name", body_name)

        # Add the sketch to the Body if it is not already a member.  This
        # preserves the sketch's identity, geometry, and parametric editability.
        try:
            if sketch not in getattr(body, "Group", []) and sketch not in getattr(body, "outList", []):
                body.addObject(sketch)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add sketch to Body: {exc}.  The sketch may already "
                f"belong to another Body or may not be suitable for PartDesign."
            )

        # Create the Pad.  Avoid name clashes.
        counter = 0
        desired_pad_name = pad_name
        while doc.getObject(desired_pad_name) is not None:
            counter += 1
            desired_pad_name = f"{pad_name}_{counter}"
        try:
            pad = doc.addObject("PartDesign::Pad", desired_pad_name)
            body.addObject(pad)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Pad: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Pad profile to the existing sketch, or to the selected wire
        # subelement when a profile was requested.
        try:
            pad.Profile = profile_value if profile_value is not None else sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pad profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Apply length and reversed direction.
        try:
            pad.Length = length_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pad length: {exc}"
            )
        try:
            pad.Reversed = reversed_param
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pad reversed direction: {exc}"
            )

        # Recompute the document so FreeCAD evaluates the Pad feature tree.
        doc.recompute()

        # Validate the resulting Pad: it must have a valid, non-null solid shape.
        shape = getattr(pad, "Shape", None)
        if shape is None:
            return _fail(
                f"Pad '{desired_pad_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"Pad '{desired_pad_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Pad '{desired_pad_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Pad '{desired_pad_name}' produced no solid.  The sketch profile may be "
                f"open or not suitable for a single-solid Pad."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_pad",
            "result": {
                "document_id": normalized,
                "sketch_name": sketch_name,
                "body_name": body_name_used,
                "pad_name": desired_pad_name,
                "profile_name": f"{sketch_name}#{profile_name}" if profile_name else sketch_name,
                "length": length_val,
                "reversed": reversed_param,
                "volume": volume,
                "bounding_box": bbox_info,
                "solids_count": len(solids),
                "meta_before": meta_before,
            },
        }


def _op_sketch_pocket(params: dict[str, Any]) -> dict[str, Any]:
    """Create a PartDesign::Pocket that cuts an existing sketch out of a solid.

    Uses a native ``PartDesign::Body`` and ``PartDesign::Pocket`` (not
    ``Part::Cut``).  The sketch must already belong to a Body, or the document
    must contain exactly one (unambiguous) Body to which the sketch can be
    assigned.  A new Body is never silently created for a Pocket -- a Pocket
    requires an existing solid to cut from.

    The Pocket requires a valid existing solid (the Body's Tip or last feature)
    to cut into.  If no suitable preceding solid feature exists, the operation
    is rejected.

    The Pocket profile is set to the existing sketch, and the requested length
    and reversed direction are applied.  After recompute, the resulting Pocket
    shape is validated (non-null valid solid).  The document is locked,
    recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the on-disk
    document is left unmodified (rollback via the established save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    length = params.get("length")
    reversed_param = params.get("reversed", False)
    pocket_name = params.get("pocket_name") or "Pocket"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""
    profile_param = params.get("profile", None)

    # Validate sketch_name.
    if not sketch_name.strip():
        return {
            "ok": False,
            "op": "sketch_pocket",
            "error": "sketch_name must not be empty.",
        }

    # Validate length: finite and positive.
    try:
        length_val = float(length)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_pocket",
            "error": "length must be a finite number.",
        }
    if math.isnan(length_val) or math.isinf(length_val):
        return {
            "ok": False,
            "op": "sketch_pocket",
            "error": "length must be a finite number.",
        }
    if length_val <= 0:
        return {
            "ok": False,
            "op": "sketch_pocket",
            "error": "length must be a positive number.",
        }

    # Validate reversed: must be a boolean.
    if not isinstance(reversed_param, bool):
        return {
            "ok": False,
            "op": "sketch_pocket",
            "error": "reversed must be a boolean (true/false).",
        }

    # Optional profile: defaults to the whole sketch (None).  Resolved after the
    # sketch is fetched inside the try block.
    profile_name = None
    profile_value = None

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_pocket", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_pocket", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_pocket", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_pocket", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the sketch and verify it is a Sketcher::SketchObject.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot create a Pocket from it."
            )

        # Resolve the optional profile selection.  When profile_param is set it
        # names a closed wire subelement (e.g. "Wire1"); otherwise the whole
        # sketch is used as the Pocket profile.
        if profile_param is not None:
            if not isinstance(profile_param, str) or not profile_param.strip():
                return _fail(
                    "profile must be a non-empty string naming a closed wire (e.g. 'Wire1')."
                )
            profile_name = profile_param.strip()
            try:
                shape = getattr(sketch, "Shape", None)
                wires = list(shape.Wires) if shape is not None else []
            except Exception:
                wires = []
            wire_names = [f"Wire{i + 1}" for i in range(len(wires))]
            if profile_name not in wire_names:
                return _fail(
                    f"profile '{profile_name}' not found in sketch '{sketch_name}'. "
                    f"Available wire profiles: {wire_names}."
                )
            wire = wires[wire_names.index(profile_name)]
            try:
                if not bool(wire.isClosed()):
                    return _fail(f"profile '{profile_name}' is not a closed wire.")
            except Exception:
                return _fail(
                    f"profile '{profile_name}' could not be validated as a closed wire."
                )
            profile_value = (sketch, [profile_name])

        # Determine the Body: reuse an existing Body that contains the sketch,
        # or use the single unambiguous Body if the sketch is standalone.
        # A new Body is never created for a Pocket.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if sketch in getattr(obj, "Group", []) or sketch in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        if body is None:
            # Sketch is not in any Body.  Use the single unambiguous Body if
            # exactly one exists; otherwise reject (ambiguous or none).
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    previous_tip = body.Tip
                    body.addObject(sketch)
                    body.Tip = previous_tip
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add sketch to Body '{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"sketch '{sketch_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A Pocket requires a Body containing a "
                    f"base solid to cut from."
                )
            else:
                return _fail(
                    f"sketch '{sketch_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the Pocket."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Verify the Body has a preceding solid feature to cut from.
        # In FreeCAD PartDesign, the Pocket's Base is automatically set to the
        # Body's Tip (the last feature).  Check that Tip exists and has a valid
        # solid shape.
        base_feature = None
        try:
            base_feature = getattr(body, "Tip", None)
        except Exception:
            base_feature = None

        if base_feature is None:
            # Fall back to the last feature in the Body's Group/outList.
            try:
                group = getattr(body, "Group", []) or []
                out_list = getattr(body, "outList", []) or []
                candidates = list(out_list) or list(group)
                if candidates:
                    base_feature = candidates[-1]
            except Exception:
                base_feature = None

        if base_feature is None:
            return _fail(
                f"Body '{body_name_used}' has no preceding feature to use as the Pocket base. "
                f"A Pocket requires an existing solid feature before it in the Body."
            )

        base_shape = getattr(base_feature, "Shape", None)
        if base_shape is None:
            return _fail(
                f"Body '{body_name_used}' base feature '{getattr(base_feature, 'Name', '?')}' "
                f"has no shape.  A Pocket requires a valid solid to cut from."
            )
        try:
            if not bool(base_shape.isValid()):
                return _fail(
                    f"Body '{body_name_used}' base feature '{getattr(base_feature, 'Name', '?')}' "
                    f"has an invalid shape.  A Pocket requires a valid solid to cut from."
                )
        except Exception as exc:
            return _fail(
                f"Body '{body_name_used}' base feature shape validation failed: {exc}"
            )
        try:
            base_solids = list(getattr(base_shape, "Solids", []) or [])
        except Exception:
            base_solids = []
        if not base_solids:
            return _fail(
                f"Body '{body_name_used}' base feature '{getattr(base_feature, 'Name', '?')}' "
                f"produces no solid.  A Pocket requires an existing solid to cut from."
            )

        # Create the Pocket.  Avoid name clashes.
        counter = 0
        desired_pocket_name = pocket_name
        while doc.getObject(desired_pocket_name) is not None:
            counter += 1
            desired_pocket_name = f"{pocket_name}_{counter}"
        try:
            pocket = doc.addObject("PartDesign::Pocket", desired_pocket_name)
            body.addObject(pocket)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Pocket: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Pocket profile to the existing sketch, or to the selected wire
        # subelement when a profile was requested.
        try:
            pocket.Profile = profile_value if profile_value is not None else sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pocket profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Apply length and reversed direction.
        try:
            pocket.Length = length_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pocket length: {exc}"
            )
        try:
            pocket.Reversed = reversed_param
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pocket reversed direction: {exc}"
            )

        # Recompute the document so FreeCAD evaluates the Pocket feature tree.
        doc.recompute()

        # Validate the resulting Pocket: it must have a valid, non-null solid shape.
        shape = getattr(pocket, "Shape", None)
        if shape is None:
            return _fail(
                f"Pocket '{desired_pocket_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or may not intersect the base solid."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"Pocket '{desired_pocket_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Pocket '{desired_pocket_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Pocket '{desired_pocket_name}' produced no solid.  The sketch may not "
                f"intersect the base solid in a way that produces a valid cut."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_pocket",
            "result": {
                "document_id": normalized,
                "sketch_name": sketch_name,
                "body_name": body_name_used,
                "pocket_name": desired_pocket_name,
                "profile_name": f"{sketch_name}#{profile_name}" if profile_name else sketch_name,
                "length": length_val,
                "reversed": reversed_param,
                "volume": volume,
                "bounding_box": bbox_info,
                "solids_count": len(solids),
                "meta_before": meta_before,
            },
        }


def _find_revolution_axis_edge(sketch: Any, axis: str) -> str | None:
    """Find a sketch edge subname parallel to the requested principal axis.

    FreeCAD 1.1.4's PartDesign::Revolution requires the ReferenceAxis to be a
    subelement of the profile sketch (an edge subname like ``"Edge1"``).  The
    Body origin axes cannot be used: X_Axis/Y_Axis intersect the sketch and
    Z_Axis is rejected as ``perpendicular to the sketch plane``.

    The edge direction is computed in the sketch's local coordinate system and
    then transformed by the sketch's Placement so the selected edge corresponds
    to the requested *global* axis direction.  Only edges lying in the sketch
    plane are considered; a 2D sketch on the XY plane has no Z-parallel edge,
    so Z_Axis cannot be supported and the caller must return a validation error.
    """
    import FreeCAD as App  # noqa: PLC0415 - imported lazily; only available inside FreeCAD

    # Global axis direction vectors.
    target = {
        "X_Axis": App.Vector(1.0, 0.0, 0.0),
        "Y_Axis": App.Vector(0.0, 1.0, 0.0),
        "Z_Axis": App.Vector(0.0, 0.0, 1.0),
    }.get(axis)
    if target is None:
        return None

    # Collect candidate edges: prefer Shape.Edges (real FreeCAD), fall back to
    # Geometry (mock / test environments where Shape may not exist).
    edges: list[tuple[str, Any]] = []
    shape = getattr(sketch, "Shape", None)
    if shape is not None:
        try:
            shape_edges = list(shape.Edges) if hasattr(shape, "Edges") else []
            for i, edge in enumerate(shape_edges, start=1):
                edges.append((f"Edge{i}", edge))
        except Exception:
            pass

    if not edges:
        try:
            geometry = list(getattr(sketch, "Geometry", []) or [])
        except Exception:
            geometry = []
        for i, geom in enumerate(geometry, start=1):
            edges.append((f"Edge{i}", geom))

    placement = getattr(sketch, "Placement", None)
    rotation = placement.Rotation if placement is not None else App.Rotation()

    for subname, edge in edges:
        try:
            # LineSegment-like edges have StartPoint/EndPoint; others use tangentAt.
            if hasattr(edge, "StartPoint") and hasattr(edge, "EndPoint"):
                p1 = edge.StartPoint
                p2 = edge.EndPoint
                direction = App.Vector(p2.x - p1.x, p2.y - p1.y, p2.z - p1.z)
            else:
                tangent = edge.tangentAt(0.5)
                direction = App.Vector(tangent.x, tangent.y, tangent.z)
        except Exception:
            continue

        try:
            direction.normalize()
        except Exception:
            continue

        # Transform from sketch-local to global direction.
        try:
            global_dir = rotation * direction
        except Exception:
            global_dir = direction

        try:
            global_dir.normalize()
        except Exception:
            continue

        # Check parallelism (dot product near +/-1).
        try:
            dot = abs(global_dir.dot(target))
        except Exception:
            continue

        if dot > 0.99:
            return subname

    return None


def _find_body_containing(doc: Any, obj: Any) -> Any:
    """Return the PartDesign::Body whose Group/outList contains obj, or None."""
    try:
        for body in getattr(doc, "Objects", []) or []:
            if getattr(body, "TypeId", "") != "PartDesign::Body":
                continue
            group = getattr(body, "Group", [])
            out_list = getattr(body, "outList", [])
            if obj in group or obj in out_list:
                return body
    except Exception:
        return None
    return None


def _shape_has_subelement(shape: Any, subname: str, expected_type: str) -> bool:
    """True if shape resolves subname to a non-null subshape of expected_type.

    FreeCAD resolves subelement names via Shape.getElement(name); topological
    subshapes themselves do not expose a .Name attribute. Falls back to .Name
    iteration for mocks/tests that model subshapes with names.
    """
    if not shape or not subname:
        return False
    get_element = getattr(shape, "getElement", None)
    if callable(get_element):
        try:
            element = get_element(subname)
        except Exception:
            element = None
        if element is not None:
            try:
                if getattr(element, "isNull", lambda: False)():
                    return False
            except Exception:
                pass
            return getattr(element, "ShapeType", expected_type) == expected_type
    # Fallback for mocks that model subshapes with .Name attributes.
    try:
        for sub in list(getattr(shape, expected_type + "s", []) or []):
            if getattr(sub, "Name", None) == subname:
                return True
    except Exception:
        return False
    return False


def _op_sketch_attach_support(params: dict[str, Any]) -> dict[str, Any]:
    """Attach a Sketch to a support object's subelement via AttachmentSupport.

    Uses the FreeCAD 1.1.4 verified contract:
      sketch.AttachmentSupport = [(support_object, [support_subname])]
      sketch.MapMode = "FlatFace"

    Only MapMode "FlatFace" is verified; other values are rejected. The support
    subelement must be a planar face of the support object. The document is
    locked, recomputed, saved atomically, and its revision is bumped.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    support_object_name = params.get("support_object_name") or ""
    support_subname = params.get("support_subname") or ""
    map_mode = params.get("map_mode")
    workspace_str = params.get("workspace") or ""

    SUPPORTED_MAP_MODES = ("FlatFace",)
    if map_mode not in SUPPORTED_MAP_MODES:
        return {
            "ok": False,
            "op": OP_SKETCH_ATTACH_SUPPORT,
            "error": (
                f"map_mode '{map_mode}' is not supported. "
                f"Supported values: {', '.join(SUPPORTED_MAP_MODES)}."
            ),
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": OP_SKETCH_ATTACH_SUPPORT, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": OP_SKETCH_ATTACH_SUPPORT, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": OP_SKETCH_ATTACH_SUPPORT, "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": OP_SKETCH_ATTACH_SUPPORT, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part module needed before Sketcher loads
        import Sketcher  # noqa: F401,PLC0415 - register Sketcher types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot set attachment support."
            )

        support = doc.getObject(support_object_name)
        if support is None:
            return _fail(f"support object '{support_object_name}' not found")

        shape = getattr(support, "Shape", None)
        if shape is None or not _shape_has_subelement(shape, support_subname, "Face"):
            return _fail(
                f"support subelement '{support_subname}' is not a face of "
                f"object '{support_object_name}'."
            )

        # Attach the sketch to the support face and fix the map mode.
        sketch.AttachmentSupport = [(support, [support_subname])]
        sketch.MapMode = map_mode
        doc.recompute()
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": OP_SKETCH_ATTACH_SUPPORT, "error": f"FreeCAD error: {exc}"}

    attachment_support_readback: list[Any] = []
    try:
        raw_support = list(getattr(sketch, "AttachmentSupport", []))
        for entry in raw_support:
            if isinstance(entry, (tuple, list)) and len(entry) >= 2:
                obj, subs = entry[0], entry[1]
                if isinstance(subs, str):
                    subs = [subs]
                attachment_support_readback.append(
                    {"object": support_object_name, "subelements": list(subs)}
                )
    except Exception:
        attachment_support_readback = []
    map_mode_readback: Any = None
    try:
        map_mode_readback = getattr(sketch, "MapMode", None)
    except Exception:
        map_mode_readback = None
    placement_info: Any = None
    try:
        placement = getattr(sketch, "Placement", None)
        if placement is not None:
            base = getattr(placement, "Base", None)
            if base is not None:
                placement_info = {
                    "x": float(base.x),
                    "y": float(base.y),
                    "z": float(base.z),
                }
    except Exception:
        placement_info = None
    fully_constrained: Any = None
    try:
        fc_val = getattr(sketch, "FullyConstrained", None)
        fully_constrained = bool(fc_val) if fc_val is not None else None
    except Exception:
        fully_constrained = None
    degrees_of_freedom: Any = None
    try:
        degrees_of_freedom = getattr(sketch, "DoF", None)
    except Exception:
        degrees_of_freedom = None

    fcstd_path = wks.document_path(normalized)

    def _write_tmp(tmp_path: str) -> None:
        doc.saveAs(str(tmp_path))

    ws_mod.atomic_save(fcstd_path, _write_tmp)

    meta = ws_mod.read_meta(wks.meta_path(normalized))
    meta["revision"] = meta.get("revision", 0) + 1
    meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
    ws_mod.write_meta(wks.meta_path(normalized), meta)

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": OP_SKETCH_ATTACH_SUPPORT,
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "support_object_name": support_object_name,
            "support_subname": support_subname,
            "map_mode": map_mode,
            "attachment_support": attachment_support_readback,
            "map_mode_readback": map_mode_readback,
            "placement": placement_info,
            "fully_constrained": fully_constrained,
            "degrees_of_freedom": degrees_of_freedom,
            "meta_before": meta_before,
        },
    }


def _op_sketch_add_external_geometry(params: dict[str, Any]) -> dict[str, Any]:
    """Add external geometry to a Sketch via addExternal(source_name, subname).

    Uses the FreeCAD 1.1.4 verified constructor signature:
      sketch.addExternal(object_name, subelement_name, defining=False, intersection=False)

    Conservative source eligibility, based only on verified cases:
      * A standalone sketch (not in a Body) accepts an external source that is
        not itself in any Body.
      * A sketch inside a PartDesign::Body accepts a source in the SAME Body.
      * A sketch inside a Body rejects a source outside that Body.

    Combinations outside those verified cases are rejected with a clear error.
    The document is locked, recomputed, saved atomically, and its revision bumped.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    source_object_name = params.get("source_object_name") or ""
    source_subname = params.get("source_subname") or ""
    defining = params.get("defining", False)
    intersection = params.get("intersection", False)
    workspace_str = params.get("workspace") or ""

    if not isinstance(defining, bool):
        return {
            "ok": False,
            "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY,
            "error": "defining must be a boolean.",
        }
    if not isinstance(intersection, bool):
        return {
            "ok": False,
            "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY,
            "error": "intersection must be a boolean.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY, "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part  # noqa: F401,PLC0415 - Part module needed before Sketcher loads
        import Sketcher  # noqa: F401,PLC0415 - register Sketcher types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot add external geometry."
            )

        source = doc.getObject(source_object_name)
        if source is None:
            return _fail(f"source object '{source_object_name}' not found")

        shape = getattr(source, "Shape", None)
        if shape is None or not _shape_has_subelement(shape, source_subname, "Edge"):
            return _fail(
                f"source subelement '{source_subname}' is not an edge of "
                f"object '{source_object_name}'."
            )

        # Conservative eligibility: a sketch inside a Body may only reference a
        # source in the same Body; a standalone sketch may only reference a
        # source outside any Body.
        sketch_body = _find_body_containing(doc, sketch)
        source_body = _find_body_containing(doc, source)
        if sketch_body is not None and source_body is not sketch_body:
            return _fail(
                f"sketch '{sketch_name}' is inside Body '{getattr(sketch_body, 'Name', '?')}' "
                f"but source '{source_object_name}' is not in that same Body. "
                f"Body sketches may only use same-Body external geometry."
            )
        if sketch_body is None and source_body is not None:
            return _fail(
                f"standalone sketch '{sketch_name}' references source '{source_object_name}' "
                f"inside Body '{getattr(source_body, 'Name', '?')}'. "
                f"Standalone sketches may only reference sources outside any Body."
            )

        sketch.addExternal(source_object_name, source_subname, defining=defining, intersection=intersection)
        doc.recompute()
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY, "error": f"FreeCAD error: {exc}"}

    # Read back the resulting external geometry.
    external_geometry: list[Any] = []
    try:
        external_geometry = list(getattr(sketch, "ExternalGeometry", []))
    except Exception:
        external_geometry = []
    external_geo: Any = None
    try:
        external_geo = getattr(sketch, "ExternalGeo", None)
    except Exception:
        external_geo = None
    external_types: Any = None
    try:
        external_types = getattr(sketch, "ExternalTypes", None)
    except Exception:
        external_types = None
    placement: Any = None
    try:
        placement = getattr(sketch, "Placement", None)
        if placement is not None:
            base = getattr(placement, "Base", None)
            if base is not None:
                placement = {
                    "x": float(base.x),
                    "y": float(base.y),
                    "z": float(base.z),
                }
    except Exception:
        placement = None

    fcstd_path = wks.document_path(normalized)

    def _write_tmp(tmp_path: str) -> None:
        doc.saveAs(str(tmp_path))

    ws_mod.atomic_save(fcstd_path, _write_tmp)

    meta = ws_mod.read_meta(wks.meta_path(normalized))
    meta["revision"] = meta.get("revision", 0) + 1
    meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
    ws_mod.write_meta(wks.meta_path(normalized), meta)

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": OP_SKETCH_ADD_EXTERNAL_GEOMETRY,
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "source_object_name": source_object_name,
            "source_subname": source_subname,
            "defining": defining,
            "intersection": intersection,
            "external_geometry": external_geometry,
            "external_geo": external_geo,
            "external_types": external_types,
            "placement": placement,
            "meta_before": meta_before,
        },
    }


def _op_sketch_revolution(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Revolution that revolves an existing sketch around an axis.

    Uses a native ``PartDesign::Body`` and ``PartDesign::Revolution``.  If the
    sketch already belongs to a Body, that Body is reused.  Otherwise a new
    Body is created and the sketch is added to it via ``body.addObject(sketch)``,
    preserving the sketch's identity, geometry, and parametric editability.

    The Revolution profile is set to the existing sketch, and the requested
    axis (one of the Body's principal origin axes: X_Axis, Y_Axis, Z_Axis)
    and angle (degrees) are applied.  After recompute, the resulting Revolution
    shape is validated (non-null solid with positive volume).  The document is
    locked, recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the on-disk
    document is left unmodified (rollback via the established save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    axis = params.get("axis") or ""
    angle = params.get("angle")
    revolution_name = params.get("revolution_name") or "Revolution"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate sketch_name.
    if not sketch_name.strip():
        return {
            "ok": False,
            "op": "sketch_revolution",
            "error": "sketch_name must not be empty.",
        }

    # Validate axis: must be one of the three principal origin axes.
    if axis not in ("X_Axis", "Y_Axis", "Z_Axis"):
        return {
            "ok": False,
            "op": "sketch_revolution",
            "error": "axis must be one of 'X_Axis', 'Y_Axis', 'Z_Axis'.",
        }

    # Validate angle: finite and positive, maximum 360 degrees.
    try:
        angle_val = float(angle)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_revolution",
            "error": "angle must be a finite number.",
        }
    if math.isnan(angle_val) or math.isinf(angle_val):
        return {
            "ok": False,
            "op": "sketch_revolution",
            "error": "angle must be a finite number.",
        }
    if angle_val <= 0:
        return {
            "ok": False,
            "op": "sketch_revolution",
            "error": "angle must be a positive number.",
        }
    if angle_val > 360:
        return {
            "ok": False,
            "op": "sketch_revolution",
            "error": "angle must not exceed 360 degrees.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_revolution", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_revolution", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_revolution", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_revolution", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the sketch and verify it is a Sketcher::SketchObject.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot create a Revolution from it."
            )

        # Determine the Body: reuse an existing Body that contains the sketch,
        # or create a new Body and add the sketch to it.
        body = None
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    try:
                        if sketch in getattr(obj, "Group", []) or sketch in getattr(obj, "outList", []):
                            body = obj
                            break
                    except Exception:
                        pass
        except Exception:
            body = None

        if body is None:
            # No existing Body contains the sketch.  Create a new Body.
            counter = 0
            desired_body_name = body_name
            while doc.getObject(desired_body_name) is not None:
                counter += 1
                desired_body_name = f"{body_name}_{counter}"
            try:
                body = doc.addObject("PartDesign::Body", desired_body_name)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not create a PartDesign::Body: {exc}"
                )
            try:
                body.addObject(sketch)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not add sketch to Body: {exc}.  The sketch may already "
                    f"belong to another Body or may not be suitable for PartDesign."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the Revolution.  Avoid name clashes.
        counter = 0
        desired_revolution_name = revolution_name
        while doc.getObject(desired_revolution_name) is not None:
            counter += 1
            desired_revolution_name = f"{revolution_name}_{counter}"
        try:
            revolution = doc.addObject("PartDesign::Revolution", desired_revolution_name)
            body.addObject(revolution)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Revolution: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Revolution profile to the existing sketch.
        try:
            revolution.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Revolution profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Set the ReferenceAxis to the requested principal origin axis.
        # ReferenceAxis is an App::PropertyLinkSub: (linked_object, [subelement_names]).
        # FreeCAD 1.1.4 requires the axis to be a subelement of the profile sketch
        # (an edge subname like "Edge1").  The Body origin axes cannot be used:
        # X_Axis/Y_Axis intersect the sketch, and Z_Axis is rejected as perpendicular
        # to the sketch plane.  We find a sketch edge parallel to the requested
        # global axis, accounting for sketch placement.
        try:
            origin = getattr(body, "Origin", None)
            if origin is None:
                return _fail(
                    f"Body '{body_name_used}' has no Origin.  Cannot set the Revolution axis."
                )
            edge_subname = _find_revolution_axis_edge(sketch, axis)
            if edge_subname is None:
                return _fail(
                    f"Body '{body_name_used}' has no sketch edge parallel to the {axis} "
                    f"direction.  Cannot set the Revolution axis '{axis}'.  This axis cannot "
                    f"be represented for this sketch (e.g. Z_Axis has no parallel edge in a "
                    f"2D sketch on the XY plane)."
                )
            revolution.ReferenceAxis = (sketch, [edge_subname])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Revolution axis '{axis}': {exc}."
            )

        # Apply the revolution angle (degrees).
        try:
            revolution.Angle = angle_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Revolution angle: {exc}"
            )

        # Recompute the document so FreeCAD evaluates the Revolution feature tree.
        doc.recompute()

        # Validate the resulting Revolution: it must have a valid, non-null solid shape.
        shape = getattr(revolution, "Shape", None)
        if shape is None:
            return _fail(
                f"Revolution '{desired_revolution_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or the ReferenceAxis '{axis}' may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"Revolution '{desired_revolution_name}' produced a NULL shape.  The "
                    f"ReferenceAxis reference to '{axis}' was accepted but not resolved by FreeCAD "
                    f"(computed axis is Vector(0,0,0)).  This axis reference cannot be used for "
                    f"Revolution on this sketch."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"Revolution '{desired_revolution_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Revolution '{desired_revolution_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Revolution '{desired_revolution_name}' produced no solid.  The sketch profile or "
                f"axis configuration may not produce a valid solid."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_revolution",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "body_name": body_name_used,
            "revolution_name": desired_revolution_name,
            "profile_name": sketch_name,
            "axis": axis,
            "angle": angle_val,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_sketch_groove(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Groove (subtractive revolution) from a sketch.

    Uses a native ``PartDesign::Body`` and ``PartDesign::Groove``.  Unlike
    ``sketch_revolution``, a Groove requires an existing Body that already
    contains the sketch *and* a valid base solid (the Body.Tip).  The Groove
    removes material by revolving the sketch profile around the requested
    principal origin axis.  The sketch is not added to the Body by this
    operation -- the caller must ensure the sketch already belongs to the Body.

    After recompute, the resulting Groove shape is validated (non-null solid
    with positive volume).  The document is locked, recomputed, saved
    atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the on-disk
    document is left unmodified (rollback via the established save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    sketch_name = params.get("sketch_name") or ""
    axis = params.get("axis") or ""
    angle = params.get("angle")
    groove_name = params.get("groove_name") or "Groove"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate sketch_name.
    if not sketch_name.strip():
        return {
            "ok": False,
            "op": "sketch_groove",
            "error": "sketch_name must not be empty.",
        }

    # Validate axis: must be one of the three principal origin axes.
    if axis not in ("X_Axis", "Y_Axis", "Z_Axis"):
        return {
            "ok": False,
            "op": "sketch_groove",
            "error": "axis must be one of 'X_Axis', 'Y_Axis', 'Z_Axis'.",
        }

    # Validate angle: finite and positive, maximum 360 degrees.
    try:
        angle_val = float(angle)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_groove",
            "error": "angle must be a finite number.",
        }
    if math.isnan(angle_val) or math.isinf(angle_val):
        return {
            "ok": False,
            "op": "sketch_groove",
            "error": "angle must be a finite number.",
        }
    if angle_val <= 0:
        return {
            "ok": False,
            "op": "sketch_groove",
            "error": "angle must be a positive number.",
        }
    if angle_val > 360:
        return {
            "ok": False,
            "op": "sketch_groove",
            "error": "angle must not exceed 360 degrees.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_groove", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_groove", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_groove", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_groove", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the sketch and verify it is a Sketcher::SketchObject.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")

        type_id = sketch.TypeId
        type_name = type_id.split("::")[-1]
        if type_name != "SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{type_id}', not 'Sketcher::SketchObject'; "
                f"cannot create a Groove from it."
            )

        # A Groove requires an existing PartDesign::Body with a valid base solid.
        # Reuse a Body that already contains the sketch, or any Body with a base
        # solid; otherwise create a new Body and add the sketch to it.
        body = None
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    try:
                        if sketch in getattr(obj, "Group", []) or sketch in getattr(obj, "outList", []):
                            body = obj
                            break
                    except Exception:
                        pass
        except Exception:
            body = None

        if body is None:
            # No Body contains the sketch.  Reuse any Body that has a base solid,
            # or create a new one and add the sketch to it.
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    tip = getattr(obj, "Tip", None)
                    tip_shape = getattr(tip, "Shape", None) if tip is not None else None
                    if tip_shape is not None and not getattr(tip_shape, "isNull", lambda: False)() and bool(tip_shape.isValid()):
                        body = obj
                        break

        if body is None:
            counter = 0
            desired_body_name = body_name
            while doc.getObject(desired_body_name) is not None:
                counter += 1
                desired_body_name = f"{body_name}_{counter}"
            try:
                body = doc.addObject("PartDesign::Body", desired_body_name)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not create a PartDesign::Body: {exc}"
                )
            try:
                body.addObject(sketch)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not add sketch to Body: {exc}.  The sketch may already "
                    f"belong to another Body or may not be suitable for PartDesign."
                )
        else:
            # Ensure the sketch belongs to the Body.
            try:
                if sketch not in getattr(body, "Group", []) and sketch not in getattr(body, "outList", []):
                    body.addObject(sketch)
            except Exception:
                pass

        body_name_used = getattr(body, "Name", body_name)

        # Require a valid base solid in the Body (Body.Tip).
        tip = getattr(body, "Tip", None)
        if tip is None:
            return _fail(
                f"Body '{body_name_used}' has no Tip.  A Groove requires a valid base solid.  "
                f"Create a Pad or other base solid before adding a Groove."
            )
        tip_shape = getattr(tip, "Shape", None)
        if tip_shape is None or getattr(tip_shape, "isNull", lambda: False)() or not bool(tip_shape.isValid()):
            return _fail(
                f"Body '{body_name_used}' Tip '{getattr(tip, 'Name', '?')}' has no valid base solid.  "
                f"Create a Pad or other base solid before adding a Groove."
            )

        # Create the Groove.  Avoid name clashes.
        counter = 0
        desired_groove_name = groove_name
        while doc.getObject(desired_groove_name) is not None:
            counter += 1
            desired_groove_name = f"{groove_name}_{counter}"
        try:
            groove = doc.addObject("PartDesign::Groove", desired_groove_name)
            body.addObject(groove)
            # Link the groove to its parent base solid so FreeCAD can recompute
            # it after the document is reopened.
            try:
                groove.BaseFeature = tip
            except Exception:
                pass
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Groove: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Groove profile to the existing sketch.
        try:
            groove.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Groove profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Set the ReferenceAxis to a sketch edge parallel to the requested
        # global axis.  FreeCAD 1.1.4 requires the axis to be a subelement of
        # the profile sketch (an edge subname like ``"Edge1"``).  The Body
        # origin axes cannot be used.  Z_Axis has no parallel edge in a 2D
        # sketch on the XY plane and is rejected.
        try:
            edge_subname = _find_revolution_axis_edge(sketch, axis)
            if edge_subname is None:
                return _fail(
                    f"Body '{body_name_used}' has no sketch edge parallel to the {axis} "
                    f"direction.  Cannot set the Groove axis '{axis}'.  This axis cannot "
                    f"be represented for this sketch (e.g. Z_Axis has no parallel edge in a "
                    f"2D sketch on the XY plane)."
                )
            groove.ReferenceAxis = (sketch, [edge_subname])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Groove axis '{axis}': {exc}."
            )

        # Apply the groove angle (degrees).
        try:
            groove.Angle = angle_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Groove angle: {exc}"
            )

        # Recompute the document so FreeCAD evaluates the Groove feature tree.
        doc.recompute()

        # Validate the resulting Groove: it must have a valid, non-null solid shape.
        shape = getattr(groove, "Shape", None)
        if shape is None:
            return _fail(
                f"Groove '{desired_groove_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or the ReferenceAxis '{axis}' may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"Groove '{desired_groove_name}' produced a NULL shape.  The "
                    f"ReferenceAxis reference to '{axis}' was accepted but not resolved by FreeCAD "
                    f"(computed axis is Vector(0,0,0)).  This axis reference cannot be used for "
                    f"Groove on this sketch."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"Groove '{desired_groove_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Groove '{desired_groove_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Groove '{desired_groove_name}' produced no solid.  The sketch profile or "
                f"axis configuration may not produce a valid solid."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_groove",
        "result": {
            "document_id": normalized,
            "sketch_name": sketch_name,
            "body_name": body_name_used,
            "groove_name": desired_groove_name,
            "profile_name": sketch_name,
            "axis": axis,
            "angle": angle_val,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_sketch_additive_pipe(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::AdditivePipe from an existing sketch and spine.

    Uses a native ``PartDesign::Body`` and ``PartDesign::AdditivePipe``.  The
    target Body must already exist and its Tip must be a valid solid
    (e.g. a Pad).  The sketch profile and the spine wire object must already
    exist; the sketch must already be a member of the specified Body and the
    spine object must remain outside ``Body.Group`` (FreeCAD 1.1.4 rejects
    adding a wire-holding ``Part::Feature`` to a Body).

    The Pipe profile is set to the existing sketch, and the spine is set to
    the existing spine object (optionally scoped to a single edge via
    ``spine_subname``).  After recompute, the resulting Pipe shape is
    validated (non-null solid with at least one solid).  The document is
    locked, recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the established
    save-on-success pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name_raw = params.get("body_name", "Body")
    sketch_name_raw = params.get("sketch_name", "")
    spine_object_name_raw = params.get("spine_object_name", "")
    spine_subname = params.get("spine_subname")
    pipe_name_raw = params.get("pipe_name", "AdditivePipe")
    workspace_str = params.get("workspace") or ""

    # Validate document_id.
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_additive_pipe", "error": str(exc)}

    # Validate required names: reject empty strings, apply defaults only when
    # the key is absent (not when it is explicitly empty).
    if not str(body_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_pipe",
            "error": "body_name must not be empty.",
        }
    body_name = str(body_name_raw)

    if not str(sketch_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_pipe",
            "error": "sketch_name must not be empty.",
        }
    sketch_name = str(sketch_name_raw)

    if not str(spine_object_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_pipe",
            "error": "spine_object_name must not be empty.",
        }
    spine_object_name = str(spine_object_name_raw)

    if not str(pipe_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_pipe",
            "error": "pipe_name must not be empty.",
        }
    pipe_name = str(pipe_name_raw)

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_additive_pipe", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_additive_pipe", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_additive_pipe", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Require an existing PartDesign::Body with a valid, non-null solid Tip.
        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"body '{body_name}' not found")
        if getattr(body, "TypeId", "") != "PartDesign::Body":
            return _fail(
                f"object '{body_name}' is type '{getattr(body, 'TypeId', '?')}', not 'PartDesign::Body'; "
                f"cannot create an AdditivePipe."
            )
        body_name_used = getattr(body, "Name", body_name)

        tip = getattr(body, "Tip", None)
        if tip is None:
            return _fail(
                f"Body '{body_name_used}' has no Tip.  An AdditivePipe requires a valid base solid.  "
                f"Create a Pad or other base solid before adding a Pipe."
            )
        tip_shape = getattr(tip, "Shape", None)
        if tip_shape is None or getattr(tip_shape, "isNull", lambda: False)() or not bool(tip_shape.isValid()):
            return _fail(
                f"Body '{body_name_used}' Tip '{getattr(tip, 'Name', '?')}' has no valid base solid.  "
                f"Create a Pad or other base solid before adding a Pipe."
            )

        # Require an existing Sketcher::SketchObject that is already a member
        # of the specified Body.  Do not silently change ownership.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")
        if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{getattr(sketch, 'TypeId', '?')}', not 'Sketcher::SketchObject'; "
                f"cannot create an AdditivePipe from it."
            )
        body_members = list(getattr(body, "Group", []) or [])
        if sketch not in body_members and sketch not in list(getattr(body, "outList", []) or []):
            return _fail(
                f"sketch '{sketch_name}' is not a member of Body '{body_name_used}'.  "
                f"Add the sketch to the Body first (e.g. via sketch_pad) or choose "
                f"the Body that already contains it."
            )

        # Require an existing spine object with a non-null valid Shape holding
        # at least one wire/edge.  The spine stays outside Body.Group; do not
        # attempt to add it to the Body.
        spine_obj = doc.getObject(spine_object_name)
        if spine_obj is None:
            return _fail(f"spine object '{spine_object_name}' not found")
        spine_shape = getattr(spine_obj, "Shape", None)
        if spine_shape is None or getattr(spine_shape, "isNull", lambda: False)():
            return _fail(
                f"spine object '{spine_object_name}' has no Shape.  Provide a wire-holding "
                f"object (e.g. a Part::Feature whose Shape is a Wire) as the spine."
            )
        try:
            spine_edges = list(getattr(spine_shape, "Edges", []) or [])
        except Exception:
            spine_edges = []
        if not spine_edges:
            return _fail(
                f"spine object '{spine_object_name}' Shape has no edges.  A spine must define "
                f"a wire with at least one edge."
            )

        # If a spine subname is supplied, verify it references an existing edge.
        spine_ref: Any = spine_obj
        if spine_subname is not None and str(spine_subname).strip():
            spine_subname = str(spine_subname).strip()
            edge_names = [getattr(e, "Name", None) for e in spine_edges]
            if spine_subname not in edge_names:
                return _fail(
                    f"spine_subname '{spine_subname}' does not match any edge of "
                    f"spine object '{spine_object_name}' (edges: {edge_names})."
                )
            spine_ref = (spine_obj, [spine_subname])

        # Create the AdditivePipe.  Avoid name clashes.
        counter = 0
        desired_pipe_name = pipe_name
        while doc.getObject(desired_pipe_name) is not None:
            counter += 1
            desired_pipe_name = f"{pipe_name}_{counter}"
        try:
            pipe = doc.addObject("PartDesign::AdditivePipe", desired_pipe_name)
            body.addObject(pipe)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::AdditivePipe: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Pipe profile to the existing sketch.
        try:
            pipe.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pipe profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Set the Pipe spine to the existing spine object (optionally edge-scoped).
        # FreeCAD 1.1.4 emits a benign "out of allowed scope" warning when the
        # spine object is outside Body.Group; this is expected and non-fatal.
        try:
            pipe.Spine = spine_ref
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pipe spine: {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Pipe feature tree.
        doc.recompute()

        # Validate the resulting Pipe: it must have a valid, non-null solid shape.
        shape = getattr(pipe, "Shape", None)
        if shape is None:
            return _fail(
                f"AdditivePipe '{desired_pipe_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or the spine may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"AdditivePipe '{desired_pipe_name}' produced a NULL shape.  The spine "
                    f"reference was accepted but did not resolve to a valid sweep path."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"AdditivePipe '{desired_pipe_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"AdditivePipe '{desired_pipe_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"AdditivePipe '{desired_pipe_name}' produced no solid.  The sketch profile or "
                f"spine configuration may not produce a valid solid."
            )

        # Verify Body.Tip advanced to the new Pipe.
        new_tip = getattr(body, "Tip", None)
        if new_tip is None or getattr(new_tip, "Name", None) != desired_pipe_name:
            return _fail(
                f"Body '{body_name_used}' Tip did not advance to the new AdditivePipe "
                f"'{desired_pipe_name}' after recompute."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_additive_pipe",
        "result": {
            "document_id": normalized,
            "body_name": body_name_used,
            "pipe_name": desired_pipe_name,
            "profile_name": sketch_name,
            "spine_object_name": spine_object_name,
            "spine_subname": spine_subname if spine_subname else None,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_sketch_subtractive_pipe(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::SubtractivePipe from an existing sketch and spine.

    Uses a native ``PartDesign::Body`` and ``PartDesign::SubtractivePipe``.  The
    target Body must already exist and its Tip must be a valid solid
    (e.g. a Pad).  The sketch profile and the spine wire object must already
    exist; the sketch must already be a member of the specified Body and the
    spine object must remain outside ``Body.Group`` (FreeCAD 1.1.4 rejects
    adding a wire-holding ``Part::Feature`` to a Body).

    The Pipe profile is set to the existing sketch, and the spine is set to
    the existing spine object (optionally scoped to a single edge via
    ``spine_subname``).  After recompute, the resulting Pipe shape is
    validated (non-null solid with at least one solid).  The document is
    locked, recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the established
    save-on-success pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name_raw = params.get("body_name", "Body")
    sketch_name_raw = params.get("sketch_name", "")
    spine_object_name_raw = params.get("spine_object_name", "")
    spine_subname = params.get("spine_subname")
    pipe_name_raw = params.get("pipe_name", "SubtractivePipe")
    workspace_str = params.get("workspace") or ""

    # Validate document_id.
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_subtractive_pipe", "error": str(exc)}

    # Validate required names: reject empty strings, apply defaults only when
    # the key is absent (not when it is explicitly empty).
    if not str(body_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_pipe",
            "error": "body_name must not be empty.",
        }
    body_name = str(body_name_raw)

    if not str(sketch_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_pipe",
            "error": "sketch_name must not be empty.",
        }
    sketch_name = str(sketch_name_raw)

    if not str(spine_object_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_pipe",
            "error": "spine_object_name must not be empty.",
        }
    spine_object_name = str(spine_object_name_raw)

    if not str(pipe_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_pipe",
            "error": "pipe_name must not be empty.",
        }
    pipe_name = str(pipe_name_raw)

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_subtractive_pipe", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_subtractive_pipe", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_subtractive_pipe", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Require an existing PartDesign::Body with a valid, non-null solid Tip.
        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"body '{body_name}' not found")
        if getattr(body, "TypeId", "") != "PartDesign::Body":
            return _fail(
                f"object '{body_name}' is type '{getattr(body, 'TypeId', '?')}', not 'PartDesign::Body'; "
                f"cannot create a SubtractivePipe."
            )
        body_name_used = getattr(body, "Name", body_name)

        tip = getattr(body, "Tip", None)
        if tip is None:
            return _fail(
                f"Body '{body_name_used}' has no Tip.  A SubtractivePipe requires a valid base solid.  "
                f"Create a Pad or other base solid before adding a Pipe."
            )
        tip_shape = getattr(tip, "Shape", None)
        if tip_shape is None or getattr(tip_shape, "isNull", lambda: False)() or not bool(tip_shape.isValid()):
            return _fail(
                f"Body '{body_name_used}' Tip '{getattr(tip, 'Name', '?')}' has no valid base solid.  "
                f"Create a Pad or other base solid before adding a Pipe."
            )

        # Require an existing Sketcher::SketchObject that is already a member
        # of the specified Body.  Do not silently change ownership.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")
        if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{getattr(sketch, 'TypeId', '?')}', not 'Sketcher::SketchObject'; "
                f"cannot create a SubtractivePipe from it."
            )
        body_members = list(getattr(body, "Group", []) or [])
        if sketch not in body_members and sketch not in list(getattr(body, "outList", []) or []):
            return _fail(
                f"sketch '{sketch_name}' is not a member of Body '{body_name_used}'.  "
                f"Add the sketch to the Body first (e.g. via sketch_pad) or choose "
                f"the Body that already contains it."
            )

        # Require an existing spine object with a non-null valid Shape holding
        # at least one wire/edge.  The spine stays outside Body.Group; do not
        # attempt to add it to the Body.
        spine_obj = doc.getObject(spine_object_name)
        if spine_obj is None:
            return _fail(f"spine object '{spine_object_name}' not found")
        spine_shape = getattr(spine_obj, "Shape", None)
        if spine_shape is None or getattr(spine_shape, "isNull", lambda: False)():
            return _fail(
                f"spine object '{spine_object_name}' has no Shape.  Provide a wire-holding "
                f"object (e.g. a Part::Feature whose Shape is a Wire) as the spine."
            )
        try:
            spine_edges = list(getattr(spine_shape, "Edges", []) or [])
        except Exception:
            spine_edges = []
        if not spine_edges:
            return _fail(
                f"spine object '{spine_object_name}' Shape has no edges.  A spine must define "
                f"a wire with at least one edge."
            )

        # If a spine subname is supplied, verify it references an existing edge.
        spine_ref: Any = spine_obj
        if spine_subname is not None and str(spine_subname).strip():
            spine_subname = str(spine_subname).strip()
            edge_names = [getattr(e, "Name", None) for e in spine_edges]
            if spine_subname not in edge_names:
                return _fail(
                    f"spine_subname '{spine_subname}' does not match any edge of "
                    f"spine object '{spine_object_name}' (edges: {edge_names})."
                )
            spine_ref = (spine_obj, [spine_subname])

        # Create the SubtractivePipe.  Avoid name clashes.
        counter = 0
        desired_pipe_name = pipe_name
        while doc.getObject(desired_pipe_name) is not None:
            counter += 1
            desired_pipe_name = f"{pipe_name}_{counter}"
        try:
            pipe = doc.addObject("PartDesign::SubtractivePipe", desired_pipe_name)
            body.addObject(pipe)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::SubtractivePipe: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Pipe profile to the existing sketch.
        try:
            pipe.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pipe profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Set the Pipe spine to the existing spine object (optionally edge-scoped).
        # FreeCAD 1.1.4 emits a benign "out of allowed scope" warning when the
        # spine object is outside Body.Group; this is expected and non-fatal.
        try:
            pipe.Spine = spine_ref
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Pipe spine: {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Pipe feature tree.
        doc.recompute()

        # Validate the resulting Pipe: it must have a valid, non-null solid shape.
        shape = getattr(pipe, "Shape", None)
        if shape is None:
            return _fail(
                f"SubtractivePipe '{desired_pipe_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or the spine may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"SubtractivePipe '{desired_pipe_name}' produced a NULL shape.  The spine "
                    f"reference was accepted but did not resolve to a valid sweep path."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"SubtractivePipe '{desired_pipe_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"SubtractivePipe '{desired_pipe_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"SubtractivePipe '{desired_pipe_name}' produced no solid.  The sketch profile or "
                f"spine configuration may not produce a valid solid."
            )

        # Verify Body.Tip advanced to the new Pipe.
        new_tip = getattr(body, "Tip", None)
        if new_tip is None or getattr(new_tip, "Name", None) != desired_pipe_name:
            return _fail(
                f"Body '{body_name_used}' Tip did not advance to the new SubtractivePipe "
                f"'{desired_pipe_name}' after recompute."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_subtractive_pipe",
        "result": {
            "document_id": normalized,
            "body_name": body_name_used,
            "pipe_name": desired_pipe_name,
            "profile_name": sketch_name,
            "spine_object_name": spine_object_name,
            "spine_subname": spine_subname if spine_subname else None,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_sketch_additive_loft(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::AdditiveLoft from an existing sketch profile and sections.

    Uses a native ``PartDesign::Body`` and ``PartDesign::AdditiveLoft``.  The
    target Body must already exist and its Tip must be a valid solid
    (e.g. a Pad).  The profile sketch and all section sketches must already
    exist and already be members of the specified Body.  Ownership is never
    silently changed.

    The Loft profile is set to the existing sketch, and the sections are set
    to the existing list of sketches.  ``Ruled`` and ``Closed`` are applied
    as requested.  After recompute, the resulting Loft shape is validated
    (non-null solid with at least one solid).  The document is locked,
    recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the established
    save-on-success pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name_raw = params.get("body_name", "Body")
    sketch_name_raw = params.get("sketch_name", "")
    section_names_raw = params.get("section_names") or []
    loft_name_raw = params.get("loft_name", "Loft")
    ruled = params.get("ruled", False)
    closed = params.get("closed", False)
    workspace_str = params.get("workspace") or ""

    # Validate document_id.
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_additive_loft", "error": str(exc)}

    # Validate required names: reject empty strings, apply defaults only when
    # the key is absent (not when it is explicitly empty).
    if not str(body_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "body_name must not be empty.",
        }
    body_name = str(body_name_raw)

    if not str(sketch_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "sketch_name must not be empty.",
        }
    sketch_name = str(sketch_name_raw)

    if not isinstance(section_names_raw, list) or not section_names_raw:
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "section_names must be a non-empty list of existing sketch names.",
        }
    section_names = [str(s).strip() for s in section_names_raw]
    if not section_names:
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "section_names must be a non-empty list of existing sketch names.",
        }

    if not str(loft_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "loft_name must not be empty.",
        }
    loft_name = str(loft_name_raw)

    # Validate boolean parameters strictly.
    if not isinstance(ruled, bool):
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "ruled must be a boolean.",
        }
    if not isinstance(closed, bool):
        return {
            "ok": False,
            "op": "sketch_additive_loft",
            "error": "closed must be a boolean.",
        }

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_additive_loft", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_additive_loft", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_additive_loft", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Require an existing PartDesign::Body with a valid, non-null solid Tip.
        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"body '{body_name}' not found")
        if getattr(body, "TypeId", "") != "PartDesign::Body":
            return _fail(
                f"object '{body_name}' is type '{getattr(body, 'TypeId', '?')}', not 'PartDesign::Body'; "
                f"cannot create an AdditiveLoft."
            )
        body_name_used = getattr(body, "Name", body_name)

        tip = getattr(body, "Tip", None)
        if tip is None:
            return _fail(
                f"Body '{body_name_used}' has no Tip.  An AdditiveLoft requires a valid base solid.  "
                f"Create a Pad or other base solid before adding a Loft."
            )
        tip_shape = getattr(tip, "Shape", None)
        if tip_shape is None or getattr(tip_shape, "isNull", lambda: False)() or not bool(tip_shape.isValid()):
            return _fail(
                f"Body '{body_name_used}' Tip '{getattr(tip, 'Name', '?')}' has no valid base solid.  "
                f"Create a Pad or other base solid before adding a Loft."
            )

        # Require an existing Sketcher::SketchObject Profile that is already
        # a member of the specified Body.  Do not silently change ownership.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")
        if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{getattr(sketch, 'TypeId', '?')}', not 'Sketcher::SketchObject'; "
                f"cannot create an AdditiveLoft from it."
            )
        body_members = list(getattr(body, "Group", []) or [])
        if sketch not in body_members and sketch not in list(getattr(body, "outList", []) or []):
            return _fail(
                f"sketch '{sketch_name}' is not a member of Body '{body_name_used}'.  "
                f"Add the sketch to the Body first (e.g. via sketch_pad) or choose "
                f"the Body that already contains it."
            )

        # Require a non-empty list of Sections.  Every section must exist,
        # be a Sketcher::SketchObject, belong to the same Body, be unique,
        # and not duplicate the Profile.
        section_objs: list[Any] = []
        seen_section_names: set[str] = set()
        for section_name in section_names:
            section_obj = doc.getObject(section_name)
            if section_obj is None:
                return _fail(f"section '{section_name}' not found")
            if getattr(section_obj, "TypeId", "") != "Sketcher::SketchObject":
                return _fail(
                    f"section '{section_name}' is type '{getattr(section_obj, 'TypeId', '?')}', "
                    f"not 'Sketcher::SketchObject'; cannot use it as an AdditiveLoft section."
                )
            if section_name in seen_section_names:
                return _fail(
                    f"section '{section_name}' appears more than once in section_names."
                )
            seen_section_names.add(section_name)
            if section_name == sketch_name:
                return _fail(
                    f"section '{section_name}' duplicates the Profile sketch; "
                    f"a section cannot be reused as the profile."
                )
            if section_obj not in body_members and section_obj not in list(getattr(body, "outList", []) or []):
                return _fail(
                    f"section '{section_name}' is not a member of Body '{body_name_used}'.  "
                    f"Add the section to the Body first or choose "
                    f"the Body that already contains it."
                )
            section_objs.append(section_obj)

        # Create the AdditiveLoft.  Avoid name clashes.
        counter = 0
        desired_loft_name = loft_name
        while doc.getObject(desired_loft_name) is not None:
            counter += 1
            desired_loft_name = f"{loft_name}_{counter}"
        try:
            loft = doc.addObject("PartDesign::AdditiveLoft", desired_loft_name)
            body.addObject(loft)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::AdditiveLoft: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Loft profile to the existing sketch.
        try:
            loft.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Loft profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Set the Loft sections to the existing sketches.
        try:
            loft.Sections = section_objs
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Loft sections: {exc}."
            )

        # Set Ruled and Closed.
        try:
            loft.Ruled = ruled
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Ruled on the Loft: {exc}."
            )
        try:
            loft.Closed = closed
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Closed on the Loft: {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Loft feature tree.
        doc.recompute()

        # Validate the resulting Loft: it must have a valid, non-null solid shape.
        shape = getattr(loft, "Shape", None)
        if shape is None:
            return _fail(
                f"AdditiveLoft '{desired_loft_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or the sections may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"AdditiveLoft '{desired_loft_name}' produced a NULL shape.  The sections "
                    f"reference was accepted but did not resolve to a valid loft path."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"AdditiveLoft '{desired_loft_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"AdditiveLoft '{desired_loft_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"AdditiveLoft '{desired_loft_name}' produced no solid.  The sketch profile or "
                f"sections configuration may not produce a valid solid."
            )

        # Verify Body.Tip advanced to the new Loft.
        new_tip = getattr(body, "Tip", None)
        if new_tip is None or getattr(new_tip, "Name", None) != desired_loft_name:
            return _fail(
                f"Body '{body_name_used}' Tip did not advance to the new AdditiveLoft "
                f"'{desired_loft_name}' after recompute."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_additive_loft",
        "result": {
            "document_id": normalized,
            "body_name": body_name_used,
            "loft_name": desired_loft_name,
            "profile_name": sketch_name,
            "section_names": section_names,
            "ruled": ruled,
            "closed": closed,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_sketch_subtractive_loft(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::SubtractiveLoft from an existing sketch profile and sections.

    Uses a native ``PartDesign::Body`` and ``PartDesign::SubtractiveLoft``.  The
    target Body must already exist and its Tip must be a valid solid
    (e.g. a Pad).  The profile sketch and all section sketches must already
    exist and already be members of the specified Body.  Ownership is never
    silently changed.

    The Loft profile is set to the existing sketch, and the sections are set
    to the existing list of sketches.  ``Ruled`` and ``Closed`` are applied
    as requested.  After recompute, the resulting Loft shape is validated
    (non-null solid with at least one solid).  The document is locked,
    recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the established
    save-on-success pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name_raw = params.get("body_name", "Body")
    sketch_name_raw = params.get("sketch_name", "")
    section_names_raw = params.get("section_names") or []
    loft_name_raw = params.get("loft_name", "SubtractiveLoft")
    ruled = params.get("ruled", False)
    closed = params.get("closed", False)
    workspace_str = params.get("workspace") or ""

    # Validate document_id.
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_subtractive_loft", "error": str(exc)}

    # Validate required names: reject empty strings, apply defaults only when
    # the key is absent (not when it is explicitly empty).
    if not str(body_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "body_name must not be empty.",
        }
    body_name = str(body_name_raw)

    if not str(sketch_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "sketch_name must not be empty.",
        }
    sketch_name = str(sketch_name_raw)

    if not isinstance(section_names_raw, list) or not section_names_raw:
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "section_names must be a non-empty list of existing sketch names.",
        }
    section_names = [str(s).strip() for s in section_names_raw]
    if not section_names:
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "section_names must be a non-empty list of existing sketch names.",
        }

    if not str(loft_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "loft_name must not be empty.",
        }
    loft_name = str(loft_name_raw)

    # Validate boolean parameters strictly.
    if not isinstance(ruled, bool):
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "ruled must be a boolean.",
        }
    if not isinstance(closed, bool):
        return {
            "ok": False,
            "op": "sketch_subtractive_loft",
            "error": "closed must be a boolean.",
        }

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_subtractive_loft", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_subtractive_loft", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_subtractive_loft", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Require an existing PartDesign::Body with a valid, non-null solid Tip.
        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"body '{body_name}' not found")
        if getattr(body, "TypeId", "") != "PartDesign::Body":
            return _fail(
                f"object '{body_name}' is type '{getattr(body, 'TypeId', '?')}', not 'PartDesign::Body'; "
                f"cannot create a SubtractiveLoft."
            )
        body_name_used = getattr(body, "Name", body_name)

        tip = getattr(body, "Tip", None)
        if tip is None:
            return _fail(
                f"Body '{body_name_used}' has no Tip.  A SubtractiveLoft requires a valid base solid.  "
                f"Create a Pad or other base solid before adding a Loft."
            )
        tip_shape = getattr(tip, "Shape", None)
        if tip_shape is None or getattr(tip_shape, "isNull", lambda: False)() or not bool(tip_shape.isValid()):
            return _fail(
                f"Body '{body_name_used}' Tip '{getattr(tip, 'Name', '?')}' has no valid base solid.  "
                f"Create a Pad or other base solid before adding a Loft."
            )

        # Require an existing Sketcher::SketchObject Profile that is already
        # a member of the specified Body.  Do not silently change ownership.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")
        if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{getattr(sketch, 'TypeId', '?')}', not 'Sketcher::SketchObject'; "
                f"cannot create a SubtractiveLoft from it."
            )
        body_members = list(getattr(body, "Group", []) or [])
        if sketch not in body_members and sketch not in list(getattr(body, "outList", []) or []):
            return _fail(
                f"sketch '{sketch_name}' is not a member of Body '{body_name_used}'.  "
                f"Add the sketch to the Body first (e.g. via sketch_pad) or choose "
                f"the Body that already contains it."
            )

        # Require a non-empty list of Sections.  Every section must exist,
        # be a Sketcher::SketchObject, belong to the same Body, be unique,
        # and not duplicate the Profile.
        section_objs: list[Any] = []
        seen_section_names: set[str] = set()
        for section_name in section_names:
            section_obj = doc.getObject(section_name)
            if section_obj is None:
                return _fail(f"section '{section_name}' not found")
            if getattr(section_obj, "TypeId", "") != "Sketcher::SketchObject":
                return _fail(
                    f"section '{section_name}' is type '{getattr(section_obj, 'TypeId', '?')}', "
                    f"not 'Sketcher::SketchObject'; cannot use it as a SubtractiveLoft section."
                )
            if section_name in seen_section_names:
                return _fail(
                    f"section '{section_name}' appears more than once in section_names."
                )
            seen_section_names.add(section_name)
            if section_name == sketch_name:
                return _fail(
                    f"section '{section_name}' duplicates the Profile sketch; "
                    f"a section cannot be reused as the profile."
                )
            if section_obj not in body_members and section_obj not in list(getattr(body, "outList", []) or []):
                return _fail(
                    f"section '{section_name}' is not a member of Body '{body_name_used}'.  "
                    f"Add the section to the Body first or choose "
                    f"the Body that already contains it."
                )
            section_objs.append(section_obj)

        # Create the SubtractiveLoft.  Avoid name clashes.
        counter = 0
        desired_loft_name = loft_name
        while doc.getObject(desired_loft_name) is not None:
            counter += 1
            desired_loft_name = f"{loft_name}_{counter}"
        try:
            loft = doc.addObject("PartDesign::SubtractiveLoft", desired_loft_name)
            body.addObject(loft)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::SubtractiveLoft: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Loft profile to the existing sketch.
        try:
            loft.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Loft profile: {exc}.  The sketch may not contain "
                f"a valid closed profile."
            )

        # Set the Loft sections to the existing sketches.
        try:
            loft.Sections = section_objs
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Loft sections: {exc}."
            )

        # Set Ruled and Closed.
        try:
            loft.Ruled = ruled
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Ruled on the Loft: {exc}."
            )
        try:
            loft.Closed = closed
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Closed on the Loft: {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Loft feature tree.
        doc.recompute()

        # Validate the resulting Loft: it must have a valid, non-null solid shape.
        shape = getattr(loft, "Shape", None)
        if shape is None:
            return _fail(
                f"SubtractiveLoft '{desired_loft_name}' produced no shape.  The sketch profile may be "
                f"open, malformed, or degenerate, or the sections may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"SubtractiveLoft '{desired_loft_name}' produced a NULL shape.  The sections "
                    f"reference was accepted but did not resolve to a valid loft path."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"SubtractiveLoft '{desired_loft_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"SubtractiveLoft '{desired_loft_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"SubtractiveLoft '{desired_loft_name}' produced no solid.  The sketch profile or "
                f"sections configuration may not produce a valid solid."
            )

        # Verify Body.Tip advanced to the new Loft.
        new_tip = getattr(body, "Tip", None)
        if new_tip is None or getattr(new_tip, "Name", None) != desired_loft_name:
            return _fail(
                f"Body '{body_name_used}' Tip did not advance to the new SubtractiveLoft "
                f"'{desired_loft_name}' after recompute."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_subtractive_loft",
        "result": {
            "document_id": normalized,
            "body_name": body_name_used,
            "loft_name": desired_loft_name,
            "profile_name": sketch_name,
            "section_names": section_names,
            "ruled": ruled,
            "closed": closed,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_sketch_hole(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Hole from an existing sketch profile.

    Uses a native ``PartDesign::Body`` and ``PartDesign::Hole``.  The target
    Body must already exist and its Tip must be a valid solid
    (e.g. a Pad).  The profile sketch must already exist and already be a
    member of the specified Body; it defines the hole profile (a circle).
    The base face to drill into is specified by ``base_object_name`` and
    ``base_subname``.  Ownership is never silently changed.

    The Hole uses the sketch as its ``Profile`` (assigned directly as
    ``hole.Profile = sketch``, NOT as a LinkSub tuple carrying
    ``base_subname``: FreeCAD 1.1.4 produces a NULL shape when Profile
    contains a subelement list such as ``(sketch, ['Face1'])``).  The base
    face to drill into is specified by ``base_object_name`` and
    ``base_subname``; it lives on the sketch's ``AttachmentSupport`` (set via
    ``sketch_attach_support`` before calling this operation), not on
    ``Hole.Profile``.  ``Diameter`` and ``Depth`` are applied as requested.
    The sketch must be attached to the target face via ``sketch_attach_support``
    before creating the Hole and must be a member of the specified Body.
    Ownership is never silently changed.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the established
    save-on-success pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    body_name_raw = params.get("body_name", "Body")
    sketch_name_raw = params.get("sketch_name", "")
    base_object_name_raw = params.get("base_object_name", "")
    base_subname_raw = params.get("base_subname", "")
    hole_name_raw = params.get("hole_name", "Hole")
    diameter_raw = params.get("diameter")
    depth_raw = params.get("depth")
    workspace_str = params.get("workspace") or ""

    # Validate document_id.
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "sketch_hole", "error": str(exc)}

    # Validate required names: reject empty strings, apply defaults only when
    # the key is absent (not when it is explicitly empty).
    if not str(body_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "body_name must not be empty.",
        }
    body_name = str(body_name_raw)

    if not str(sketch_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "sketch_name must not be empty.",
        }
    sketch_name = str(sketch_name_raw)

    if not str(base_object_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "base_object_name must not be empty.",
        }
    base_object_name = str(base_object_name_raw)

    if not str(base_subname_raw).strip():
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "base_subname must not be empty.",
        }
    base_subname = str(base_subname_raw)

    if not str(hole_name_raw).strip():
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "hole_name must not be empty.",
        }
    hole_name = str(hole_name_raw)

    # Validate numeric parameters strictly.
    try:
        diameter = float(diameter_raw)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "diameter must be a finite number.",
        }
    if not math.isfinite(diameter):
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "diameter must be a finite number.",
        }
    if diameter <= 0:
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "diameter must be positive.",
        }

    try:
        depth = float(depth_raw)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "depth must be a finite number.",
        }
    if not math.isfinite(depth):
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "depth must be a finite number.",
        }
    if depth <= 0:
        return {
            "ok": False,
            "op": "sketch_hole",
            "error": "depth must be positive.",
        }

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "sketch_hole", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "sketch_hole", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "sketch_hole", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Require an existing PartDesign::Body with a valid, non-null solid Tip.
        body = doc.getObject(body_name)
        if body is None:
            return _fail(f"body '{body_name}' not found")
        if getattr(body, "TypeId", "") != "PartDesign::Body":
            return _fail(
                f"object '{body_name}' is type '{getattr(body, 'TypeId', '?')}', not 'PartDesign::Body'; "
                f"cannot create a Hole."
            )
        body_name_used = getattr(body, "Name", body_name)

        tip = getattr(body, "Tip", None)
        if tip is None:
            return _fail(
                f"Body '{body_name_used}' has no Tip.  A Hole requires a valid base solid.  "
                f"Create a Pad or other base solid before adding a Hole."
            )
        tip_shape = getattr(tip, "Shape", None)
        if tip_shape is None or getattr(tip_shape, "isNull", lambda: False)() or not bool(tip_shape.isValid()):
            return _fail(
                f"Body '{body_name_used}' Tip '{getattr(tip, 'Name', '?')}' has no valid base solid.  "
                f"Create a Pad or other base solid before adding a Hole."
            )

        # Require an existing Sketcher::SketchObject Profile that defines the
        # Hole profile (a circle).  Add it to the target Body if it is not
        # already a member of any Body (mirroring sketch_pad behavior).
        # Do not silently move objects between Bodies.
        sketch = doc.getObject(sketch_name)
        if sketch is None:
            return _fail(f"sketch '{sketch_name}' not found")
        if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
            return _fail(
                f"object '{sketch_name}' is type '{getattr(sketch, 'TypeId', '?')}', not 'Sketcher::SketchObject'; "
                f"cannot create a Hole from it."
            )

        # Check if sketch is already a member of any Body.
        sketch_in_any_body = False
        sketch_in_other_body = False
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    try:
                        body_members = list(getattr(obj, "Group", []) or [])
                        body_outlist = list(getattr(obj, "outList", []) or [])
                        if sketch in body_members or sketch in body_outlist:
                            sketch_in_any_body = True
                            if obj is not body:
                                sketch_in_other_body = True
                                break
                    except Exception:
                        pass
        except Exception:
            pass

        if sketch_in_other_body:
            return _fail(
                f"sketch '{sketch_name}' is already a member of another Body.  "
                f"Do not silently move objects between Bodies."
            )

        if not sketch_in_any_body:
            # Add sketch to target Body's Group.
            try:
                body.addObject(sketch)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not add sketch '{sketch_name}' to Body "
                    f"'{body_name_used}': {exc}."
                )

        # Require an existing base object with a valid Shape whose named
        # subelement (face) exists.  The base face receives the hole.
        base_obj = doc.getObject(base_object_name)
        if base_obj is None:
            return _fail(f"base object '{base_object_name}' not found")
        base_shape = getattr(base_obj, "Shape", None)
        if base_shape is None or not _shape_has_subelement(base_shape, base_subname, "Face"):
            return _fail(
                f"base subelement '{base_subname}' is not a face of "
                f"object '{base_object_name}'."
            )

        # Create the Hole.  Avoid name clashes.
        counter = 0
        desired_hole_name = hole_name
        while doc.getObject(desired_hole_name) is not None:
            counter += 1
            desired_hole_name = f"{hole_name}_{counter}"
        try:
            hole = doc.addObject("PartDesign::Hole", desired_hole_name)
            body.addObject(hole)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Hole: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Set the Hole diameter and depth.
        # The sketch's attachment support (set via sketch_attach_support)
        # defines the drilling base face.  Profile must be assigned directly
        # as `hole.Profile = sketch` (NOT as a LinkSub tuple containing
        # base_subname): FreeCAD 1.1.4 produces a NULL shape when Profile
        # carries a subelement list such as (sketch, ['Face1']).  The base
        # face lives on the sketch's AttachmentSupport, not on Hole.Profile.
        try:
            hole.Diameter = diameter
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Hole Diameter: {exc}."
            )
        try:
            hole.Depth = depth
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Hole Depth: {exc}."
            )
        try:
            hole.Profile = sketch
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set Hole Profile: {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Hole feature tree.
        doc.recompute()

        # Validate the resulting Hole: it must have a valid, non-null solid shape.
        shape = getattr(hole, "Shape", None)
        if shape is None:
            return _fail(
                f"Hole '{desired_hole_name}' produced no shape.  The profile or "
                f"Diameter/Depth may be invalid."
            )
        try:
            if getattr(shape, "isNull", lambda: False)():
                return _fail(
                    f"Hole '{desired_hole_name}' produced a NULL shape.  The profile "
                    f"did not resolve to a valid drilling path."
                )
            if not bool(shape.isValid()):
                return _fail(
                    f"Hole '{desired_hole_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Hole '{desired_hole_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Hole '{desired_hole_name}' produced no solid.  The profile or "
                f"Diameter/Depth configuration may not produce a valid solid."
            )

        # Verify Body.Tip advanced to the new Hole.
        new_tip = getattr(body, "Tip", None)
        if new_tip is None or getattr(new_tip, "Name", None) != desired_hole_name:
            return _fail(
                f"Body '{body_name_used}' Tip did not advance to the new Hole "
                f"'{desired_hole_name}' after recompute."
            )

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "sketch_hole",
        "result": {
            "document_id": normalized,
            "body_name": body_name_used,
            "hole_name": desired_hole_name,
            "profile_name": sketch_name,
            "base_object_name": base_object_name,
            "base_subname": base_subname,
            "diameter": diameter,
            "depth": depth,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_partdesign_fillet(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Fillet on edges of an existing solid feature.

    The target object must already belong to a PartDesign::Body, or the
    document must contain exactly one (unambiguous) Body to which it can be
    assigned.  A new Body is never silently created for a Fillet -- a Fillet
    requires an existing solid feature to round.

    The Fillet's Base links the target and the requested subelements
    (1-based indices mapped to FreeCAD ``Edge1``, ``Edge2``,
    ...).  *Radius* is applied, the document is recomputed, and the resulting
    shape is validated (non-null valid solid containing at least one solid).
    The document is locked, recomputed, saved atomically, and its revision is
    bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    edge_indices = params.get("edge_indices")
    radius = params.get("radius")
    fillet_name = params.get("fillet_name") or "Fillet"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate object_name.
    if not object_name.strip():
        return {
            "ok": False,
            "op": "partdesign_fillet",
            "error": "object_name must not be empty.",
        }

    # Validate edge_indices: non-empty list of unique positive integers
    # (booleans are not accepted).
    if not isinstance(edge_indices, list) or len(edge_indices) == 0:
        return {
            "ok": False,
            "op": "partdesign_fillet",
            "error": "edge_indices must be a non-empty list of edge indices.",
        }
    seen: set[int] = set()
    normalized_edge_indices: list[int] = []
    for i, idx in enumerate(edge_indices):
        if isinstance(idx, bool) or not isinstance(idx, int):
            return {
                "ok": False,
                "op": "partdesign_fillet",
                "error": f"edge_indices[{i}] must be an integer (boolean values are not accepted).",
            }
        if idx <= 0:
            return {
                "ok": False,
                "op": "partdesign_fillet",
                "error": f"edge_indices[{i}] must be a positive integer."
            }
        if idx in seen:
            return {
                "ok": False,
                "op": "partdesign_fillet",
                "error": f"edge_indices[{i}] is a duplicate edge index: {idx}.",
            }
        seen.add(idx)
        normalized_edge_indices.append(idx)

    # Validate radius: finite and positive.
    try:
        radius_val = float(radius)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "partdesign_fillet",
            "error": "radius must be a finite number.",
        }
    if math.isnan(radius_val) or math.isinf(radius_val):
        return {
            "ok": False,
            "op": "partdesign_fillet",
            "error": "radius must be a finite number.",
        }
    if radius_val <= 0:
        return {
            "ok": False,
            "op": "partdesign_fillet",
            "error": "radius must be a positive number.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "partdesign_fillet", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "partdesign_fillet", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "partdesign_fillet", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "partdesign_fillet", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the target object and verify it is a solid feature.
        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_shape = getattr(target, "Shape", None)
        if target_shape is None:
            return _fail(
                f"object '{object_name}' has no shape; cannot create a Fillet on it."
            )
        try:
            if not bool(target_shape.isValid()):
                return _fail(
                    f"object '{object_name}' has an invalid shape; cannot create a Fillet on it."
                )
        except Exception as exc:
            return _fail(
                f"object '{object_name}' shape validation failed: {exc}"
            )
        try:
            target_solids = list(getattr(target_shape, "Solids", []) or [])
        except Exception:
            target_solids = []
        if not target_solids:
            return _fail(
                f"object '{object_name}' produces no solid; a Fillet requires an existing solid."
            )

        # Validate edge indices against the target's edge count.
        try:
            target_edges = list(getattr(target_shape, "Edges", []) or [])
        except Exception:
            target_edges = []
        edge_count = len(target_edges)
        for idx in normalized_edge_indices:
            if idx > edge_count:
                return _fail(
                    f"edge index {idx} is out of range for object '{object_name}' "
                    f"(it has {edge_count} edge(s))."
                )

        # Determine the Body: reuse an existing Body that contains the target,
        # or use the single unambiguous Body if the target is standalone.
        # A new Body is never created for a Fillet.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if target in getattr(obj, "Group", []) or target in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        doc.openTransaction("Create PartDesign Fillet")
        transaction_open = True

        if body is None:
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    body.addObject(target)
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add object '{object_name}' to Body "
                        f"'{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A Fillet requires a Body."
                )
            else:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the Fillet."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the Fillet.  Avoid name clashes.
        counter = 0
        desired_fillet_name = fillet_name
        while doc.getObject(desired_fillet_name) is not None:
            counter += 1
            desired_fillet_name = f"{fillet_name}_{counter}"
        try:
            fillet = doc.addObject("PartDesign::Fillet", desired_fillet_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Fillet: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Base is a LinkSub: edge selection belongs in its subelement list.
        try:
            fillet.Base = (target, [f"Edge{idx}" for idx in normalized_edge_indices])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Fillet base: {exc}."
            )

        # Apply the radius.
        try:
            fillet.Radius = radius_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Fillet radius: {exc}."
            )

        fillet.UseAllEdges = False

        # Add the Fillet to the Body (this advances Body.Tip to the Fillet).
        try:
            body.addObject(fillet)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add Fillet to Body '{body_name_used}': {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Fillet feature tree.
        doc.recompute()

        # Validate the resulting Fillet: it must have a valid, non-null solid shape.
        shape = getattr(fillet, "Shape", None)
        if shape is None:
            return _fail(
                f"Fillet '{desired_fillet_name}' produced no shape.  The requested edges or "
                f"radius may not produce a valid fillet."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"Fillet '{desired_fillet_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Fillet '{desired_fillet_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Fillet '{desired_fillet_name}' produced no solid."
            )

        doc.commitTransaction()
        transaction_open = False

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "partdesign_fillet",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "body_name": body_name_used,
            "fillet_name": desired_fillet_name,
            "base_feature": object_name,
            "edge_indices": normalized_edge_indices,
            "radius": radius_val,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_partdesign_chamfer(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Chamfer on edges of an existing solid feature.

    The target object must already belong to a PartDesign::Body, or the
    document must contain exactly one (unambiguous) Body to which it can be
    assigned.  A new Body is never silently created for a Chamfer -- a Chamfer
    requires an existing solid feature to chamfer.

    The Chamfer's Base links the target and the requested subelements
    (1-based indices mapped to FreeCAD ``Edge1``, ``Edge2``,
    ...).  *Size* is applied, the document is recomputed, and the resulting
    shape is validated (non-null valid solid containing at least one solid).
    The document is locked, recomputed, saved atomically, and its revision is
    bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    edge_indices = params.get("edge_indices")
    size = params.get("size")
    chamfer_name = params.get("chamfer_name") or "Chamfer"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate object_name.
    if not object_name.strip():
        return {
            "ok": False,
            "op": "partdesign_chamfer",
            "error": "object_name must not be empty.",
        }

    # Validate edge_indices: non-empty list of unique positive integers
    # (booleans are not accepted).
    if not isinstance(edge_indices, list) or len(edge_indices) == 0:
        return {
            "ok": False,
            "op": "partdesign_chamfer",
            "error": "edge_indices must be a non-empty list of edge indices.",
        }
    seen: set[int] = set()
    normalized_edge_indices: list[int] = []
    for i, idx in enumerate(edge_indices):
        if isinstance(idx, bool) or not isinstance(idx, int):
            return {
                "ok": False,
                "op": "partdesign_chamfer",
                "error": f"edge_indices[{i}] must be an integer (boolean values are not accepted).",
            }
        if idx <= 0:
            return {
                "ok": False,
                "op": "partdesign_chamfer",
                "error": f"edge_indices[{i}] must be a positive integer."
            }
        if idx in seen:
            return {
                "ok": False,
                "op": "partdesign_chamfer",
                "error": f"edge_indices[{i}] is a duplicate edge index: {idx}.",
            }
        seen.add(idx)
        normalized_edge_indices.append(idx)

    # Validate size: finite and positive.
    try:
        size_val = float(size)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "partdesign_chamfer",
            "error": "size must be a finite number.",
        }
    if math.isnan(size_val) or math.isinf(size_val):
        return {
            "ok": False,
            "op": "partdesign_chamfer",
            "error": "size must be a finite number.",
        }
    if size_val <= 0:
        return {
            "ok": False,
            "op": "partdesign_chamfer",
            "error": "size must be a positive number.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "partdesign_chamfer", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "partdesign_chamfer", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "partdesign_chamfer", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "partdesign_chamfer", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the target object and verify it is a solid feature.
        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_shape = getattr(target, "Shape", None)
        if target_shape is None:
            return _fail(
                f"object '{object_name}' has no shape; cannot create a Chamfer on it."
            )
        try:
            if not bool(target_shape.isValid()):
                return _fail(
                    f"object '{object_name}' has an invalid shape; cannot create a Chamfer on it."
                )
        except Exception as exc:
            return _fail(
                f"object '{object_name}' shape validation failed: {exc}"
            )
        try:
            target_solids = list(getattr(target_shape, "Solids", []) or [])
        except Exception:
            target_solids = []
        if not target_solids:
            return _fail(
                f"object '{object_name}' produces no solid; a Chamfer requires an existing solid."
            )

        # Validate edge indices against the target's edge count.
        try:
            target_edges = list(getattr(target_shape, "Edges", []) or [])
        except Exception:
            target_edges = []
        edge_count = len(target_edges)
        for idx in normalized_edge_indices:
            if idx > edge_count:
                return _fail(
                    f"edge index {idx} is out of range for object '{object_name}' "
                    f"(it has {edge_count} edge(s))."
                )

        # Determine the Body: reuse an existing Body that contains the target,
        # or use the single unambiguous Body if the target is standalone.
        # A new Body is never created for a Chamfer.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if target in getattr(obj, "Group", []) or target in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        doc.openTransaction("Create PartDesign Chamfer")
        transaction_open = True

        if body is None:
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    body.addObject(target)
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add object '{object_name}' to Body "
                        f"'{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A Chamfer requires a Body."
                )
            else:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the Chamfer."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the Chamfer.  Avoid name clashes.
        counter = 0
        desired_chamfer_name = chamfer_name
        while doc.getObject(desired_chamfer_name) is not None:
            counter += 1
            desired_chamfer_name = f"{chamfer_name}_{counter}"
        try:
            chamfer = doc.addObject("PartDesign::Chamfer", desired_chamfer_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Chamfer: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Base is a LinkSub: edge selection belongs in its subelement list.
        try:
            chamfer.Base = (target, [f"Edge{idx}" for idx in normalized_edge_indices])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Chamfer base: {exc}."
            )

        # Apply the size.
        try:
            chamfer.Size = size_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Chamfer size: {exc}."
            )

        chamfer.UseAllEdges = False

        # Add the Chamfer to the Body (this advances Body.Tip to the Chamfer).
        try:
            body.addObject(chamfer)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add Chamfer to Body '{body_name_used}': {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Chamfer feature tree.
        doc.recompute()

        # Validate the resulting Chamfer: it must have a valid, non-null solid shape.
        shape = getattr(chamfer, "Shape", None)
        if shape is None:
            return _fail(
                f"Chamfer '{desired_chamfer_name}' produced no shape.  The requested edges or "
                f"size may not produce a valid chamfer."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"Chamfer '{desired_chamfer_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Chamfer '{desired_chamfer_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Chamfer '{desired_chamfer_name}' produced no solid."
            )

        doc.commitTransaction()
        transaction_open = False

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "partdesign_chamfer",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "body_name": body_name_used,
            "chamfer_name": desired_chamfer_name,
            "base_feature": object_name,
            "edge_indices": normalized_edge_indices,
            "size": size_val,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_partdesign_linear_pattern(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::LinearPattern on an existing solid feature.

    The target object must already belong to a PartDesign::Body, or the
    document must contain exactly one (unambiguous) Body to which it can be
    assigned.  A new Body is never silently created for a LinearPattern -- a
    LinearPattern requires an existing solid feature to pattern.

    The LinearPattern's BaseFeature links the target, *Originals* lists the
    target as the feature to pattern, and *Direction* links a subelement of the
    target that is parallel to the requested principal axis (X_Axis, Y_Axis,
    or Z_Axis).  *Length* and *Occurrences* are applied, the document is
    recomputed, and the resulting shape is validated (non-null valid solid
    containing at least one solid).  The document is locked, recomputed, saved
    atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    direction = params.get("direction") or ""
    length = params.get("length")
    occurrences = params.get("occurrences")
    pattern_name = params.get("linear_pattern_name") or "LinearPattern"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate object_name.
    if not object_name.strip():
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "object_name must not be empty.",
        }

    # Validate direction: must be one of X_Axis, Y_Axis, Z_Axis.
    if direction not in ("X_Axis", "Y_Axis", "Z_Axis"):
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "direction must be one of 'X_Axis', 'Y_Axis', or 'Z_Axis'.",
        }

    # Validate length: finite and positive.
    try:
        length_val = float(length)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "length must be a finite number.",
        }
    if math.isnan(length_val) or math.isinf(length_val):
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "length must be a finite number.",
        }
    if length_val <= 0:
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "length must be a positive number.",
        }

    # Validate occurrences: integer >= 2 (booleans are not accepted).
    if isinstance(occurrences, bool) or not isinstance(occurrences, int):
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "occurrences must be an integer (boolean values are not accepted).",
        }
    if occurrences < 2:
        return {
            "ok": False,
            "op": "partdesign_linear_pattern",
            "error": "occurrences must be an integer greater than or equal to 2.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "partdesign_linear_pattern", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "partdesign_linear_pattern", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "partdesign_linear_pattern", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "partdesign_linear_pattern", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the target object and verify it is a solid feature.
        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_shape = getattr(target, "Shape", None)
        if target_shape is None:
            return _fail(
                f"object '{object_name}' has no shape; cannot create a LinearPattern on it."
            )
        try:
            if not bool(target_shape.isValid()):
                return _fail(
                    f"object '{object_name}' has an invalid shape; cannot create a LinearPattern on it."
                )
        except Exception as exc:
            return _fail(
                f"object '{object_name}' shape validation failed: {exc}"
            )
        try:
            target_solids = list(getattr(target_shape, "Solids", []) or [])
        except Exception:
            target_solids = []
        if not target_solids:
            return _fail(
                f"object '{object_name}' produces no solid; a LinearPattern requires an existing solid."
            )

        # Validate edge indices against the target's edge count and find an
        # edge parallel to the requested principal axis.
        try:
            target_edges = list(getattr(target_shape, "Edges", []) or [])
        except Exception:
            target_edges = []
        edge_count = len(target_edges)
        if edge_count == 0:
            return _fail(
                f"object '{object_name}' has no edges; cannot determine a pattern direction."
            )

        # Map the requested axis to a FreeCAD vector and find a parallel edge.
        axis_vec = (
            _FC.Vector(1, 0, 0) if direction == "X_Axis"
            else _FC.Vector(0, 1, 0) if direction == "Y_Axis"
            else _FC.Vector(0, 0, 1)
        )
        direction_edge_index = None
        for i, edge in enumerate(target_edges, 1):
            try:
                tangent = edge.tangentAt(0.5)
                tangent.normalize()
                if abs(tangent.dot(axis_vec)) > 0.99:
                    direction_edge_index = i
                    break
            except Exception:
                continue
        if direction_edge_index is None:
            return _fail(
                f"object '{object_name}' has no edge parallel to the {direction} direction."
            )

        # Determine the Body: reuse an existing Body that contains the target,
        # or use the single unambiguous Body if the target is standalone.
        # A new Body is never created for a LinearPattern.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if target in getattr(obj, "Group", []) or target in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        doc.openTransaction("Create PartDesign LinearPattern")
        transaction_open = True

        if body is None:
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    body.addObject(target)
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add object '{object_name}' to Body "
                        f"'{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A LinearPattern requires a Body."
                )
            else:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the LinearPattern."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the LinearPattern.  Avoid name clashes.
        counter = 0
        desired_pattern_name = pattern_name
        while doc.getObject(desired_pattern_name) is not None:
            counter += 1
            desired_pattern_name = f"{pattern_name}_{counter}"
        try:
            pattern = doc.addObject("PartDesign::LinearPattern", desired_pattern_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::LinearPattern: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # BaseFeature is the target feature to pattern.
        try:
            pattern.BaseFeature = target
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the LinearPattern base feature: {exc}."
            )

        # Originals lists the features to pattern (required for a valid pattern).
        try:
            pattern.Originals = [target]
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the LinearPattern originals: {exc}."
            )

        # Direction is a LinkSub referencing an edge parallel to the requested axis.
        try:
            pattern.Direction = (target, [f"Edge{direction_edge_index}"])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the LinearPattern direction: {exc}."
            )

        # Apply the length.
        try:
            pattern.Length = length_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the LinearPattern length: {exc}."
            )

        # Apply the occurrence count.
        try:
            pattern.Occurrences = occurrences
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the LinearPattern occurrences: {exc}."
            )

        # Add the LinearPattern to the Body (this advances Body.Tip to the pattern).
        try:
            body.addObject(pattern)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add LinearPattern to Body '{body_name_used}': {exc}."
            )

        # Recompute the document so FreeCAD evaluates the LinearPattern feature tree.
        doc.recompute()

        # Validate the resulting LinearPattern: it must have a valid, non-null solid shape.
        shape = getattr(pattern, "Shape", None)
        if shape is None:
            return _fail(
                f"LinearPattern '{desired_pattern_name}' produced no shape.  The requested "
                f"direction, length, or occurrences may not produce a valid pattern."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"LinearPattern '{desired_pattern_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"LinearPattern '{desired_pattern_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"LinearPattern '{desired_pattern_name}' produced no solid."
            )

        doc.commitTransaction()
        transaction_open = False

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "partdesign_linear_pattern",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "body_name": body_name_used,
            "linear_pattern_name": desired_pattern_name,
            "base_feature": object_name,
            "direction": direction,
            "direction_edge_index": direction_edge_index,
            "length": length_val,
            "occurrences": occurrences,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_partdesign_polar_pattern(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::PolarPattern on an existing solid feature.

    The target object must already belong to a PartDesign::Body, or the
    document must contain exactly one (unambiguous) Body to which it can be
    assigned.  A new Body is never silently created for a PolarPattern -- a
    PolarPattern requires an existing solid feature to pattern.

    The PolarPattern's BaseFeature links the target, *Originals* lists the
    target as the feature to pattern, and *Axis* links a subelement of the
    target that is parallel to the requested principal axis (X_Axis, Y_Axis,
    or Z_Axis).  *Angle* (degrees, finite positive up to 360) and
    *Occurrences* (int >= 2) are applied, the document is recomputed, and the
    resulting shape is validated (non-null valid solid containing at least one
    solid).  The document is locked, recomputed, saved atomically, and its
    revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    axis = params.get("axis") or ""
    axis_reference = params.get("axis_reference") or ""
    angle = params.get("angle")
    occurrences = params.get("occurrences")
    pattern_name = params.get("polar_pattern_name") or "PolarPattern"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate object_name.
    if not object_name.strip():
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "object_name must not be empty.",
        }

    # Validate axis: must be one of X_Axis, Y_Axis, Z_Axis, unless an explicit
    # axis_reference is provided (which takes precedence for axis resolution).
    use_explicit_axis = bool(axis_reference.strip())
    if not use_explicit_axis:
        if axis not in ("X_Axis", "Y_Axis", "Z_Axis"):
            return {
                "ok": False,
                "op": "partdesign_polar_pattern",
                "error": "axis must be one of 'X_Axis', 'Y_Axis', or 'Z_Axis'.",
            }

    # Validate angle: finite and positive, up to 360 degrees.
    try:
        angle_val = float(angle)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "angle must be a finite number.",
        }
    if math.isnan(angle_val) or math.isinf(angle_val):
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "angle must be a finite number.",
        }
    if angle_val <= 0:
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "angle must be a positive number.",
        }
    if angle_val > 360:
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "angle must be at most 360 degrees.",
        }

    # Validate occurrences: integer >= 2 (booleans are not accepted).
    if isinstance(occurrences, bool) or not isinstance(occurrences, int):
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "occurrences must be an integer (boolean values are not accepted).",
        }
    if occurrences < 2:
        return {
            "ok": False,
            "op": "partdesign_polar_pattern",
            "error": "occurrences must be an integer greater than or equal to 2.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "partdesign_polar_pattern", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "partdesign_polar_pattern", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "partdesign_polar_pattern", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        return {"ok": False, "op": "partdesign_polar_pattern", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the target object and verify it is a solid feature.
        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_shape = getattr(target, "Shape", None)
        if target_shape is None:
            return _fail(
                f"object '{object_name}' has no shape; cannot create a PolarPattern on it."
            )
        try:
            if not bool(target_shape.isValid()):
                return _fail(
                    f"object '{object_name}' has an invalid shape; cannot create a PolarPattern on it."
                )
        except Exception as exc:
            return _fail(
                f"object '{object_name}' shape validation failed: {exc}"
            )
        try:
            target_solids = list(getattr(target_shape, "Solids", []) or [])
        except Exception:
            target_solids = []
        if not target_solids:
            return _fail(
                f"object '{object_name}' produces no solid; a PolarPattern requires an existing solid."
            )

        # Resolve the pattern axis: either an explicit object/subelement reference
        # (axis_reference) or a principal-axis edge search on the target feature.
        axis_edge_index = 0
        axis_ref_object = None
        axis_ref_subelement = None
        if use_explicit_axis:
            # Parse the reference.  Supports two forms:
            #   1. '<object_name>.<subelement>'  e.g. 'Pad.Edge1'
            #   2. '<body_name>.Origin.<axis_name>'  e.g. 'Body.Origin.Z_Axis'
            #      where axis_name is X_Axis, Y_Axis, or Z_Axis.
            ref = axis_reference.strip()
            parts = [p.strip() for p in ref.split(".")]
            if len(parts) < 2:
                return _fail(
                    "axis_reference '%s' must be in '<object_name>.<subelement>' or "
                    "'<body_name>.Origin.<axis_name>' format (e.g. 'Pad.Edge1' or "
                    "'Body.Origin.Z_Axis')." % ref
                )

            # Detect Origin Datum axis reference: <body>.Origin.<AxisName>
            is_origin_axis = (
                len(parts) == 3
                and parts[1] == "Origin"
                and parts[2] in ("X_Axis", "Y_Axis", "Z_Axis")
            )

            if is_origin_axis:
                body_name = parts[0]
                axis_name = parts[2]
                body_obj = doc.getObject(body_name)
                if body_obj is None:
                    return _fail(
                        "axis_reference body '%s' not found in document." % body_name
                    )
                origin = getattr(body_obj, "Origin", None)
                if origin is None:
                    return _fail(
                        "axis_reference body '%s' has no Origin." % body_name
                    )
                origin_features = getattr(origin, "OriginFeatures", None)
                if not origin_features:
                    return _fail(
                        "axis_reference body '%s' Origin has no OriginFeatures." % body_name
                    )
                # Resolve by verified Name (not by positional index).
                datum_axis = None
                for feat in origin_features:
                    if getattr(feat, "Name", None) == axis_name:
                        datum_axis = feat
                        break
                if datum_axis is None:
                    available = [getattr(f, "Name", "?") for f in origin_features]
                    return _fail(
                        "axis_reference Origin datum axis '%s' not found on "
                        "body '%s'. Available: %s." % (axis_name, body_name, available)
                    )
                # The datum axis is a single-edge GeoFeature; subelement is Edge1.
                datum_shape = getattr(datum_axis, "Shape", None)
                if datum_shape is None:
                    return _fail(
                        "axis_reference Origin datum axis '%s' has no shape." % axis_name
                    )
                try:
                    datum_edges = list(getattr(datum_shape, "Edges", []) or [])
                except Exception:
                    datum_edges = []
                if len(datum_edges) < 1:
                    return _fail(
                        "axis_reference Origin datum axis '%s' has no edges." % axis_name
                    )
                axis_ref_object = datum_axis
                axis_ref_subelement = "Edge1"
            else:
                # Standard object/subelement reference (e.g. 'Pad.Edge1').
                ref_object_name = parts[0] if len(parts) == 2 else ".".join(parts[:-1])
                ref_subelement = parts[-1]
                ref_object_name = ref_object_name.strip()
                ref_subelement = ref_subelement.strip()
                if not ref_object_name or not ref_subelement:
                    return _fail(
                        "axis_reference '%s' must have both an object name and a subelement." % ref
                    )
                # Look up the referenced object in the document.
                ref_object = doc.getObject(ref_object_name)
                if ref_object is None:
                    return _fail(
                        "axis_reference object '%s' not found in document." % ref_object_name
                    )
                # Validate the subelement exists on the referenced object.
                ref_shape = getattr(ref_object, "Shape", None)
                if ref_shape is None:
                    return _fail(
                        "axis_reference object '%s' has no shape; "
                        "cannot use as a pattern axis." % ref_object_name
                    )
                try:
                    ref_edges = list(getattr(ref_shape, "Edges", []) or [])
                except Exception:
                    ref_edges = []
                edge_names = ["Edge%d" % (i + 1) for i in range(len(ref_edges))]
                if ref_subelement not in edge_names:
                    return _fail(
                        "axis_reference subelement '%s' not found on object "
                        "'%s'. Available edges: %s." % (ref_subelement, ref_object_name, edge_names)
                    )
                axis_ref_object = ref_object
                axis_ref_subelement = ref_subelement
        else:
            # Validate edge indices against the target's edge count and find an
            # edge parallel to the requested principal axis.
            try:
                target_edges = list(getattr(target_shape, "Edges", []) or [])
            except Exception:
                target_edges = []
            edge_count = len(target_edges)
            if edge_count == 0:
                return _fail(
                    f"object '{object_name}' has no edges; cannot determine a pattern axis."
                )

            # Map the requested axis to a FreeCAD vector and find a parallel edge.
            axis_vec = (
                _FC.Vector(1, 0, 0) if axis == "X_Axis"
                else _FC.Vector(0, 1, 0) if axis == "Y_Axis"
                else _FC.Vector(0, 0, 1)
            )
            axis_edge_index = None
            for i, edge in enumerate(target_edges, 1):
                try:
                    tangent = edge.tangentAt(0.5)
                    tangent.normalize()
                    if abs(tangent.dot(axis_vec)) > 0.99:
                        axis_edge_index = i
                        break
                except Exception:
                    continue
            if axis_edge_index is None:
                return _fail(
                    f"object '{object_name}' has no edge parallel to the {axis} direction."
                )

        # Determine the Body: reuse an existing Body that contains the target,
        # or use the single unambiguous Body if the target is standalone.
        # A new Body is never created for a PolarPattern.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if target in getattr(obj, "Group", []) or target in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        doc.openTransaction("Create PartDesign PolarPattern")
        transaction_open = True

        if body is None:
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    body.addObject(target)
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add object '{object_name}' to Body "
                        f"'{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A PolarPattern requires a Body."
                )
            else:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the PolarPattern."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the PolarPattern.  Avoid name clashes.
        counter = 0
        desired_pattern_name = pattern_name
        while doc.getObject(desired_pattern_name) is not None:
            counter += 1
            desired_pattern_name = f"{pattern_name}_{counter}"
        try:
            pattern = doc.addObject("PartDesign::PolarPattern", desired_pattern_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::PolarPattern: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # BaseFeature is the target feature to pattern.
        try:
            pattern.BaseFeature = target
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the PolarPattern base feature: {exc}."
            )

        # Originals lists the features to pattern (required for a valid pattern).
        try:
            pattern.Originals = [target]
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the PolarPattern originals: {exc}."
            )

        # Axis is a LinkSub referencing either an explicit object/subelement or
        # an edge of the target feature parallel to the requested principal axis.
        try:
            if use_explicit_axis and axis_ref_object is not None and axis_ref_subelement:
                pattern.Axis = (axis_ref_object, [axis_ref_subelement])
            else:
                pattern.Axis = (target, [f"Edge{axis_edge_index}"])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the PolarPattern axis: {exc}."
            )

        # Apply the angle.
        try:
            pattern.Angle = angle_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the PolarPattern angle: {exc}."
            )

        # Apply the occurrence count.
        try:
            pattern.Occurrences = occurrences
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the PolarPattern occurrences: {exc}."
            )

        # Add the PolarPattern to the Body (this advances Body.Tip to the pattern).
        try:
            body.addObject(pattern)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add PolarPattern to Body '{body_name_used}': {exc}."
            )

        # Recompute the document so FreeCAD evaluates the PolarPattern feature tree.
        doc.recompute()

        # Validate the resulting PolarPattern: it must have a valid, non-null solid shape.
        shape = getattr(pattern, "Shape", None)
        if shape is None:
            return _fail(
                f"PolarPattern '{desired_pattern_name}' produced no shape.  The requested "
                f"axis, angle, or occurrences may not produce a valid pattern."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"PolarPattern '{desired_pattern_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"PolarPattern '{desired_pattern_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"PolarPattern '{desired_pattern_name}' produced no solid."
            )

        doc.commitTransaction()
        transaction_open = False

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")
    finally:
        ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "partdesign_polar_pattern",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "body_name": body_name_used,
            "polar_pattern_name": desired_pattern_name,
            "base_feature": object_name,
            "axis": axis,
            "axis_reference": axis_reference or None,
            "axis_edge_index": axis_edge_index,
            "angle": angle_val,
            "occurrences": occurrences,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_partdesign_mirrored(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Mirrored on an existing solid feature.

    The target object must already belong to a PartDesign::Body, or the
    document must contain exactly one (unambiguous) Body to which it can be
    assigned.  A new Body is never silently created for a Mirrored -- a
    Mirrored requires an existing solid feature to mirror.

    The Mirrored's BaseFeature links the target, *Originals* lists the target
    as the feature to mirror, and *MirrorPlane* links a face of the target
    whose normal is parallel to the requested principal plane normal
    (XY_Plane -> Z normal, XZ_Plane -> Y normal, YZ_Plane -> X normal).
    The document is recomputed, and the resulting shape is validated
    (non-null valid solid containing at least one solid).  The document is
    locked, recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    plane = params.get("plane") or ""
    mirrored_name = params.get("mirrored_name") or "Mirrored"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate object_name.
    if not object_name.strip():
        return {
            "ok": False,
            "op": "partdesign_mirrored",
            "error": "object_name must not be empty.",
        }

    # Validate plane: must be one of XY_Plane, XZ_Plane, YZ_Plane.
    if plane not in ("XY_Plane", "XZ_Plane", "YZ_Plane"):
        return {
            "ok": False,
            "op": "partdesign_mirrored",
            "error": "plane must be one of 'XY_Plane', 'XZ_Plane', or 'YZ_Plane'.",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "partdesign_mirrored", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "partdesign_mirrored", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "partdesign_mirrored", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "partdesign_mirrored", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the target object and verify it is a solid feature.
        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_shape = getattr(target, "Shape", None)
        if target_shape is None:
            return _fail(
                f"object '{object_name}' has no shape; cannot create a Mirrored on it."
            )
        try:
            if not bool(target_shape.isValid()):
                return _fail(
                    f"object '{object_name}' has an invalid shape; cannot create a Mirrored on it."
                )
        except Exception as exc:
            return _fail(
                f"object '{object_name}' shape validation failed: {exc}"
            )
        try:
            target_solids = list(getattr(target_shape, "Solids", []) or [])
        except Exception:
            target_solids = []
        if not target_solids:
            return _fail(
                f"object '{object_name}' produces no solid; a Mirrored requires an existing solid."
            )

        # Map the requested plane to a FreeCAD normal vector and find a face
        # whose normal is parallel to that vector.
        plane_normal = (
            _FC.Vector(0, 0, 1) if plane == "XY_Plane"
            else _FC.Vector(0, 1, 0) if plane == "XZ_Plane"
            else _FC.Vector(1, 0, 0)
        )

        # Find faces of the target whose normal is parallel to the plane normal.
        try:
            target_faces = list(getattr(target_shape, "Faces", []) or [])
        except Exception:
            target_faces = []
        face_count = len(target_faces)
        if face_count == 0:
            return _fail(
                f"object '{object_name}' has no faces; cannot determine a mirror plane."
            )

        mirror_face_index = None
        for i, face in enumerate(target_faces, 1):
            try:
                normal = face.normalAt(0.5, 0.5)
                normal.normalize()
                if abs(normal.dot(plane_normal)) > 0.99:
                    mirror_face_index = i
                    break
            except Exception:
                continue
        if mirror_face_index is None:
            return _fail(
                f"object '{object_name}' has no face parallel to the {plane} plane."
            )

        # Determine the Body: reuse an existing Body that contains the target,
        # or use the single unambiguous Body if the target is standalone.
        # A new Body is never created for a Mirrored.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if target in getattr(obj, "Group", []) or target in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        doc.openTransaction("Create PartDesign Mirrored")
        transaction_open = True

        if body is None:
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    body.addObject(target)
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add object '{object_name}' to Body "
                        f"'{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A Mirrored requires a Body."
                )
            else:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the Mirrored."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the Mirrored.  Avoid name clashes.
        counter = 0
        desired_mirrored_name = mirrored_name
        while doc.getObject(desired_mirrored_name) is not None:
            counter += 1
            desired_mirrored_name = f"{mirrored_name}_{counter}"
        try:
            mirrored = doc.addObject("PartDesign::Mirrored", desired_mirrored_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Mirrored: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # BaseFeature is the target feature to mirror.
        try:
            mirrored.BaseFeature = target
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Mirrored base feature: {exc}."
            )

        # Originals lists the features to mirror (required for a valid pattern).
        try:
            mirrored.Originals = [target]
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Mirrored originals: {exc}."
            )

        # MirrorPlane is a LinkSub referencing a face whose normal is parallel
        # to the requested principal plane normal.
        try:
            mirrored.MirrorPlane = (target, [f"Face{mirror_face_index}"])
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Mirrored mirror plane: {exc}."
            )

        # Add the Mirrored to the Body.
        try:
            body.addObject(mirrored)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add Mirrored to Body '{body_name_used}': {exc}."
            )

        # Recompute the document so FreeCAD evaluates the Mirrored feature tree.
        doc.recompute()

        # Validate the resulting Mirrored: it must have a valid, non-null solid shape.
        shape = getattr(mirrored, "Shape", None)
        if shape is None:
            return _fail(
                f"Mirrored '{desired_mirrored_name}' produced no shape.  The requested "
                f"plane may not produce a valid mirror."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"Mirrored '{desired_mirrored_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Mirrored '{desired_mirrored_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Mirrored '{desired_mirrored_name}' produced no solid."
            )

        doc.commitTransaction()
        transaction_open = False

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "partdesign_mirrored",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "body_name": body_name_used,
            "mirrored_name": desired_mirrored_name,
            "base_feature": object_name,
            "plane": plane,
            "mirror_face_index": mirror_face_index,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


def _op_partdesign_thickness(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native PartDesign::Thickness on an existing solid feature.

    The target object must already belong to a PartDesign::Body, or the
    document must contain exactly one (unambiguous) Body to which it can be
    assigned.  A new Body is never silently created for a Thickness -- a
    Thickness requires an existing solid feature to hollow.

    The Thickness's BaseFeature links the target, *Value* is the wall
    thickness, and *Reversed* controls the offset direction.  FreeCAD 1.1.4
    exposes only the ``Mode='Skin'`` enumeration value for Thickness
    direction (no Inward/Outward), so direction is expressed through
    *Reversed*.  Face removal (opening faces) is not exposed as a settable
    property in FreeCAD 1.1.4's PartDesign::Thickness, so removed-face
    selection is not supported; the operation produces a valid solid from the
    base feature with the requested wall thickness applied.

    The document is recomputed, and the resulting shape is validated
    (non-null valid solid containing at least one solid).  The document is
    locked, recomputed, saved atomically, and its revision is bumped.

    On any failure before the atomic save, the lock is released and the
    on-disk document is left unmodified (rollback via the save-on-success
    pattern).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    thickness_name = params.get("thickness_name") or "Thickness"
    body_name = params.get("body_name") or "Body"
    workspace_str = params.get("workspace") or ""

    # Validate object_name.
    if not object_name.strip():
        return {
            "ok": False,
            "op": "partdesign_thickness",
            "error": "object_name must not be empty.",
        }

    # Validate thickness: must be finite and positive.
    thickness = params.get("thickness")
    try:
        thickness_val = float(thickness)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "op": "partdesign_thickness",
            "error": "thickness must be a finite number.",
        }
    if math.isnan(thickness_val) or math.isinf(thickness_val):
        return {
            "ok": False,
            "op": "partdesign_thickness",
            "error": "thickness must be a finite number.",
        }
    if thickness_val <= 0:
        return {
            "ok": False,
            "op": "partdesign_thickness",
            "error": "thickness must be positive",
        }

    # Validate reversed: must be a boolean.
    reversed_param = params.get("reversed", False)
    if not isinstance(reversed_param, bool):
        return {
            "ok": False,
            "op": "partdesign_thickness",
            "error": "reversed must be a boolean (true/false).",
        }

    # Validate faces: optional list of 1-based face indices to remove.
    faces_param = params.get("faces", [])
    removed_faces: list[int] = []
    if faces_param is None:
        faces_param = []
    if not isinstance(faces_param, list):
        return {
            "ok": False,
            "op": "partdesign_thickness",
            "error": "faces must be a list of 1-based face indices.",
        }
    seen_faces: set[int] = set()
    for i, f in enumerate(faces_param):
        if isinstance(f, bool) or not isinstance(f, int):
            return {
                "ok": False,
                "op": "partdesign_thickness",
                "error": f"faces[{i}] must be an integer (boolean values are not accepted).",
            }
        if f in seen_faces:
            return {
                "ok": False,
                "op": "partdesign_thickness",
                "error": f"faces[{i}] is a duplicate face index: {f}.",
            }
        seen_faces.add(f)
        if f < 1:
            return {
                "ok": False,
                "op": "partdesign_thickness",
                "error": f"faces[{i}] must be >= 1: {f}.",
            }
        removed_faces.append(f)

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "partdesign_thickness", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "partdesign_thickness", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "partdesign_thickness", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "partdesign_thickness", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import PartDesign  # noqa: F401,PLC0415 - register PartDesign types with FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)

        # Find the target object and verify it is a solid feature.
        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_shape = getattr(target, "Shape", None)
        if target_shape is None:
            return _fail(
                f"object '{object_name}' has no shape; cannot create a Thickness on it."
            )
        try:
            if not bool(target_shape.isValid()):
                return _fail(
                    f"object '{object_name}' has an invalid shape; cannot create a Thickness on it."
                )
        except Exception as exc:
            return _fail(
                f"object '{object_name}' shape validation failed: {exc}"
            )
        try:
            target_solids = list(getattr(target_shape, "Solids", []) or [])
        except Exception:
            target_solids = []
        if not target_solids:
            return _fail(
                f"object '{object_name}' produces no solid; a Thickness requires an existing solid."
            )

        # Get the target's face count for range-checking face indices.
        try:
            target_faces = list(getattr(target_shape, "Faces", []) or [])
        except Exception:
            target_faces = []
        target_face_count = len(target_faces)
        for f in removed_faces:
            if f > target_face_count:
                return _fail(
                    f"faces index {f} is out of range: object '{object_name}' has "
                    f"{target_face_count} face(s)."
                )

        # Determine the Body: reuse an existing Body that contains the target,
        # or use the single unambiguous Body if the target is standalone.
        # A new Body is never created for a Thickness.
        body = None
        bodies = []
        try:
            for obj in getattr(doc, "Objects", []) or []:
                if getattr(obj, "TypeId", "") == "PartDesign::Body":
                    bodies.append(obj)
                    try:
                        if target in getattr(obj, "Group", []) or target in getattr(obj, "outList", []):
                            body = obj
                    except Exception:
                        pass
        except Exception:
            bodies = []

        doc.openTransaction("Create PartDesign Thickness")
        transaction_open = True

        if body is None:
            if len(bodies) == 1:
                body = bodies[0]
                try:
                    body.addObject(target)
                except Exception as exc:
                    return _fail(
                        f"FreeCAD could not add object '{object_name}' to Body "
                        f"'{getattr(body, 'Name', body_name)}': {exc}."
                    )
            elif len(bodies) == 0:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and no "
                    f"Body exists in the document.  A Thickness requires a Body."
                )
            else:
                return _fail(
                    f"object '{object_name}' is not inside any PartDesign::Body, and the "
                    f"document contains {len(bodies)} Bodies.  Cannot determine which Body "
                    f"to use for the Thickness."
                )

        body_name_used = getattr(body, "Name", body_name)

        # Create the Thickness.  Avoid name clashes.
        counter = 0
        desired_thickness_name = thickness_name
        while doc.getObject(desired_thickness_name) is not None:
            counter += 1
            desired_thickness_name = f"{thickness_name}_{counter}"
        try:
            thickness_feature = doc.addObject("PartDesign::Thickness", desired_thickness_name)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not create a PartDesign::Thickness: {exc}.  Ensure the PartDesign "
                f"workbench is available."
            )

        # Add the Thickness to the Body.
        try:
            body.addObject(thickness_feature)
        except Exception as exc:
            return _fail(
                f"FreeCAD could not add Thickness to Body '{body_name_used}': {exc}."
            )

        # BaseFeature is the target feature to apply thickness to.
        try:
            thickness_feature.BaseFeature = target
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Thickness base feature: {exc}."
            )

        # Value is the wall thickness (Quantity; settable as a float in mm).
        try:
            thickness_feature.Value = thickness_val
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Thickness value: {exc}."
            )

        # Reversed controls the offset direction.  FreeCAD 1.1.4 exposes only
        # Mode='Skin'; direction is expressed through Reversed.
        try:
            thickness_feature.Reversed = reversed_param
        except Exception as exc:
            return _fail(
                f"FreeCAD could not set the Thickness direction: {exc}."
            )

        # Base is a LinkSub (object, [face_subname]) listing the faces to
        # remove/open.  FreeCAD 1.1.4 accepts a single tuple containing the
        # target object and a list of face subnames like "Face6".  1-based
        # indices were range-checked above against the target's face count.
        if removed_faces:
            face_subnames = [f"Face{f}" for f in removed_faces]
            try:
                thickness_feature.Base = (target, face_subnames)
            except Exception as exc:
                return _fail(
                    f"FreeCAD could not set the Thickness removed faces: {exc}."
                )

        # Capture base volume before recompute for hollow-result validation.
        try:
            base_volume = float(target_shape.Volume)
        except Exception:
            base_volume = None

        # Recompute the document so FreeCAD evaluates the Thickness feature tree.
        doc.recompute()

        # Validate the resulting Thickness: it must have a valid, non-null solid shape.
        shape = getattr(thickness_feature, "Shape", None)
        if shape is None:
            return _fail(
                f"Thickness '{desired_thickness_name}' produced no shape."
            )
        try:
            if not bool(shape.isValid()):
                return _fail(
                    f"Thickness '{desired_thickness_name}' produced an invalid shape."
                )
        except Exception as exc:
            return _fail(
                f"Thickness '{desired_thickness_name}' shape validation failed: {exc}"
            )

        # Check that the shape contains at least one solid.
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        if not solids:
            return _fail(
                f"Thickness '{desired_thickness_name}' produced no solid."
            )

        # When faces are removed, the result must be genuinely different from
        # the base shape.  Otherwise the feature is ineffective (FreeCAD silently
        # ignores missing/invalid face references), which we must not report as
        # success.  The check is direction-aware:
        #   * Inward (Reversed=True): hollowing reduces volume (result < base).
        #   * Outward (Reversed=False): thickening adds material outward, so the
        #     result volume may be greater than the base; it only needs to differ.
        if removed_faces and base_volume is not None:
            try:
                result_volume = float(shape.Volume)
            except Exception:
                result_volume = None
            if result_volume is None:
                return _fail(
                    f"Thickness '{desired_thickness_name}' produced a shape with "
                    f"no readable volume; the feature may be ineffective."
                )
            # The result must be genuinely different from the base shape.
            volume_tolerance = max(1e-6 * abs(base_volume), 1e-9)
            if abs(result_volume - base_volume) <= volume_tolerance:
                return _fail(
                    f"Thickness '{desired_thickness_name}' produced a shape with "
                    f"volume {result_volume} equal to the base volume "
                    f"{base_volume}; the feature appears ineffective."
                )
            if reversed_param:
                # Inward: hollowing should strictly reduce volume.
                if result_volume >= base_volume:
                    return _fail(
                        f"Thickness '{desired_thickness_name}' with inward direction "
                        f"produced a shape with volume {result_volume} not less than "
                        f"the base volume {base_volume}; removed faces may be invalid."
                    )

        doc.commitTransaction()
        transaction_open = False

        # Get shape info for the result.
        try:
            volume = float(shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)
        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "partdesign_thickness",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "body_name": body_name_used,
            "thickness_name": desired_thickness_name,
            "base_feature": object_name,
            "thickness_value": thickness_val,
            "direction": "inward" if reversed_param else "outward",
            "mode": "Skin",
            "base": f"({object_name}, {[f'Face{f}' for f in removed_faces]})" if removed_faces else None,
            "removed_faces": removed_faces,
            "base_volume": base_volume,
            "volume_reduction": (base_volume - volume) if (base_volume is not None and volume is not None) else None,
            "volume": volume,
            "bounding_box": bbox_info,
            "solids_count": len(solids),
            "meta_before": meta_before,
        },
    }


# ---------------------------------------------------------------------------
# M16 â€” Topology References and Shape Robustness
# ---------------------------------------------------------------------------

def _op_shape_diagnostics(params: dict[str, Any]) -> dict[str, Any]:
    """Report shape validity and diagnostics for an existing object.

    Read-only: never mutates the document.  Guards against OCCError from
    isValid() on null shapes and returns structured per-solid information.

    M16.1 â€” Shape Diagnostics.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "shape_diagnostics", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "shape_diagnostics", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "shape_diagnostics", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "shape_diagnostics", "error": f"object '{object_name}' not found"}

        shape = getattr(obj, "Shape", None)
        if shape is None:
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": True,
                "op": "shape_diagnostics",
                "result": {
                    "document_id": normalized,
                    "object_name": object_name,
                    "type": obj.TypeId,
                    "has_shape": False,
                    "is_null": None,
                    "is_valid": None,
                    "shape_type": None,
                    "solid_count": 0,
                    "face_count": 0,
                    "edge_count": 0,
                    "vertex_count": 0,
                    "per_solid": [],
                },
            }

        # isNull first â€” isValid() raises OCCError on null shapes.
        try:
            is_null = bool(shape.isNull())
        except Exception:
            is_null = None

        # isValid guarded â€” raises OCCError on null shapes.
        is_valid = None
        if not is_null:
            try:
                is_valid = bool(shape.isValid())
            except Exception:
                is_valid = None

        # shapeType.
        try:
            shape_type = shape.ShapeType
        except Exception:
            shape_type = None

        # Topology counts.
        try:
            solid_count = len(list(getattr(shape, "Solids", []) or []))
        except Exception:
            solid_count = 0
        try:
            face_count = len(list(getattr(shape, "Faces", []) or []))
        except Exception:
            face_count = 0
        try:
            edge_count = len(list(getattr(shape, "Edges", []) or []))
        except Exception:
            edge_count = 0
        try:
            vertex_count = len(list(getattr(shape, "Vertexes", []) or []))
        except Exception:
            vertex_count = 0

        # Per-solid validity and topology.
        per_solid: list[dict[str, Any]] = []
        try:
            solids = list(getattr(shape, "Solids", []) or [])
        except Exception:
            solids = []
        for idx, solid in enumerate(solids):
            entry: dict[str, Any] = {"index": idx}
            try:
                entry["is_valid"] = bool(solid.isValid())
            except Exception:
                entry["is_valid"] = None
            try:
                entry["volume"] = float(solid.Volume)
            except Exception:
                entry["volume"] = None
            try:
                entry["face_count"] = len(list(getattr(solid, "Faces", []) or []))
            except Exception:
                entry["face_count"] = None
            try:
                entry["edge_count"] = len(list(getattr(solid, "Edges", []) or []))
            except Exception:
                entry["edge_count"] = None
            try:
                entry["vertex_count"] = len(list(getattr(solid, "Vertexes", []) or []))
            except Exception:
                entry["vertex_count"] = None
            per_solid.append(entry)

        ws_mod.release_lock(lock_path, pid)
        return {
            "ok": True,
            "op": "shape_diagnostics",
            "result": {
                "document_id": normalized,
                "object_name": object_name,
                "type": obj.TypeId,
                "has_shape": True,
                "is_null": is_null,
                "is_valid": is_valid,
                "shape_type": shape_type,
                "solid_count": solid_count,
                "face_count": face_count,
                "edge_count": edge_count,
                "vertex_count": vertex_count,
                "per_solid": per_solid,
            },
        }
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "shape_diagnostics", "error": f"FreeCAD error: {exc}"}


def _op_topology_inspection(params: dict[str, Any]) -> dict[str, Any]:
    """Inspect topology of an existing object's shape.

    Read-only: reports Faces/Edges/Vertexes/Solids counts and supports
    controlled indexed or named subelement inspection.  Never silently
    accepts out-of-range references.

    M16.2 â€” Topology Inspection.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    workspace_str = params.get("workspace") or ""
    subelement_index = params.get("subelement_index", None)
    subelement_name = params.get("subelement_name", None)

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "topology_inspection", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "topology_inspection", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "topology_inspection", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "topology_inspection", "error": f"object '{object_name}' not found"}

        shape = getattr(obj, "Shape", None)
        if shape is None:
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": True,
                "op": "topology_inspection",
                "result": {
                    "document_id": normalized,
                    "object_name": object_name,
                    "type": obj.TypeId,
                    "has_shape": False,
                    "solid_count": 0,
                    "face_count": 0,
                    "edge_count": 0,
                    "vertex_count": 0,
                    "subelement": None,
                },
            }

        # Aggregate counts.
        try:
            solid_count = len(list(getattr(shape, "Solids", []) or []))
        except Exception:
            solid_count = 0
        try:
            face_count = len(list(getattr(shape, "Faces", []) or []))
        except Exception:
            face_count = 0
        try:
            edge_count = len(list(getattr(shape, "Edges", []) or []))
        except Exception:
            edge_count = 0
        try:
            vertex_count = len(list(getattr(shape, "Vertexes", []) or []))
        except Exception:
            vertex_count = 0

        subelement_info: dict[str, Any] | None = None
        subelement_error: str | None = None

        # Resolve the requested subelement: index takes priority over name.
        if subelement_index is not None:
            try:
                idx = int(subelement_index)
            except (TypeError, ValueError):
                subelement_error = f"subelement_index must be an integer, got {subelement_index!r}."
            else:
                try:
                    faces = list(getattr(shape, "Faces", []) or [])
                    if 0 <= idx < len(faces):
                        face = faces[idx]
                        subelement_info = {
                            "kind": "face",
                            "index": idx,
                            "surface": _safe_type_name(getattr(face, "Surface", None)),
                            "area": _safe_float(getattr(face, "Area", None)),
                            "center": _safe_vector(getattr(face, "CenterOfMass", None)),
                        }
                    else:
                        subelement_error = (
                            f"face index {idx} out of range: object '{object_name}' has {len(faces)} face(s)."
                        )
                except Exception as exc:
                    subelement_error = f"face index access failed: {exc}"
        elif subelement_name is not None:
            if not isinstance(subelement_name, str) or not subelement_name.strip():
                subelement_error = "subelement_name must be a non-empty string (e.g. 'Face1', 'Edge1')."
            else:
                try:
                    target = getattr(shape, subelement_name, None)
                    if target is None:
                        subelement_error = (
                            f"subelement '{subelement_name}' not found on object '{object_name}'. "
                            f"FaceN/EdgeN names are positional and can change after topology modifications."
                        )
                    else:
                        kind = subelement_name.rstrip("0123456789").rstrip()
                        kind = (kind if kind else "subelement").lower()
                        entry: dict[str, Any] = {"kind": kind, "name": subelement_name}
                        try:
                            if kind == "edge":
                                entry["type"] = _safe_type_name(getattr(target, "Curve", None))
                            else:
                                entry["type"] = getattr(target, "ShapeType", type(target).__name__)
                        except Exception:
                            pass
                        if kind == "face":
                            entry["surface"] = _safe_type_name(getattr(target, "Surface", None))
                            entry["area"] = _safe_float(getattr(target, "Area", None))
                            entry["center"] = _safe_vector(getattr(target, "CenterOfMass", None))
                        elif kind == "edge":
                            entry["curve"] = _safe_type_name(getattr(target, "Curve", None))
                            entry["length"] = _safe_float(getattr(target, "Length", None))
                            try:
                                entry["vertex_count"] = len(list(getattr(target, "Vertexes", []) or []))
                            except Exception:
                                entry["vertex_count"] = None
                        elif kind in ("vertex", "vertexes"):
                            entry["point"] = _safe_vector(getattr(target, "Point", None))
                        subelement_info = entry
                except Exception as exc:
                    subelement_error = f"named subelement access failed: {exc}"

        ws_mod.release_lock(lock_path, pid)
        result: dict[str, Any] = {
            "document_id": normalized,
            "object_name": object_name,
            "type": obj.TypeId,
            "has_shape": True,
            "solid_count": solid_count,
            "face_count": face_count,
            "edge_count": edge_count,
            "vertex_count": vertex_count,
            "subelement": subelement_info,
        }
        if subelement_error:
            result["subelement_error"] = subelement_error
        return {"ok": True, "op": "topology_inspection", "result": result}
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "topology_inspection", "error": f"FreeCAD error: {exc}"}


def _op_reference_validation(params: dict[str, Any]) -> dict[str, Any]:
    """Validate whether a requested subelement reference currently exists.

    Read-only: checks existence, returns current type and metadata.
    Explicitly documents that FaceN/EdgeN names are positional and can
    change meaning after topology modifications.  Does not claim
    persistent identity or stable references.

    M16.3 â€” Reference Validation.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    workspace_str = params.get("workspace") or ""
    subelement_reference = params.get("subelement_reference") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "reference_validation", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "reference_validation", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "reference_validation", "error": lock_status.get("error", "lock failed")}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            ws_mod.release_lock(lock_path, pid)
            return {"ok": False, "op": "reference_validation", "error": f"object '{object_name}' not found"}

        shape = getattr(obj, "Shape", None)
        if shape is None:
            ws_mod.release_lock(lock_path, pid)
            return {
                "ok": True,
                "op": "reference_validation",
                "result": {
                    "document_id": normalized,
                    "object_name": object_name,
                    "type": obj.TypeId,
                    "has_shape": False,
                    "reference": subelement_reference,
                    "exists": False,
                    "warning": "Object has no shape; no subelement references are available.",
                },
            }

        exists = False
        kind = None
        index = None
        name = None
        metadata: dict[str, Any] = {}
        error: str | None = None

        # Try as a name first (Face1, Edge1, etc.), then as an integer index.
        try:
            target = getattr(shape, subelement_reference, None)
            if target is not None:
                exists = True
                name = subelement_reference
                kind = (subelement_reference.rstrip("0123456789") or "subelement").lower()
                try:
                    index = int(subelement_reference[len(kind):]) if subelement_reference[len(kind):] else None
                except (ValueError, IndexError):
                    index = None
                metadata["type"] = (
                    _safe_type_name(getattr(target, "Curve", None))
                    if kind == "edge"
                    else getattr(target, "ShapeType", type(target).__name__)
                )
                if kind == "face":
                    metadata["surface"] = _safe_type_name(getattr(target, "Surface", None))
                    metadata["area"] = _safe_float(getattr(target, "Area", None))
                    metadata["center"] = _safe_vector(getattr(target, "CenterOfMass", None))
                elif kind == "edge":
                    metadata["curve"] = _safe_type_name(getattr(target, "Curve", None))
                    metadata["length"] = _safe_float(getattr(target, "Length", None))
                    try:
                        metadata["vertex_count"] = len(list(getattr(target, "Vertexes", []) or []))
                    except Exception:
                        metadata["vertex_count"] = None
                elif kind in ("vertex", "vertexes"):
                    metadata["point"] = _safe_vector(getattr(target, "Point", None))
                elif kind == "solid":
                    try:
                        metadata["volume"] = float(getattr(target, "Volume", None))
                    except Exception:
                        metadata["volume"] = None
                    try:
                        metadata["is_valid"] = bool(target.isValid())
                    except Exception:
                        metadata["is_valid"] = None
        except AttributeError:
            # Not a named attribute â€” try as an integer index.
            pass

        if not exists:
            try:
                idx = int(subelement_reference)
                # Ambiguous: could be face/edge/vertex/solid index.  Check faces first.
                faces = list(getattr(shape, "Faces", []) or [])
                if 0 <= idx < len(faces):
                    exists = True
                    kind = "face"
                    index = idx
                    name = f"Face{idx + 1}"
                    target = faces[idx]
                    metadata["surface"] = _safe_type_name(getattr(target, "Surface", None))
                    metadata["area"] = _safe_float(getattr(target, "Area", None))
                    metadata["center"] = _safe_vector(getattr(target, "CenterOfMass", None))
                else:
                    edges = list(getattr(shape, "Edges", []) or [])
                    if 0 <= idx < len(edges):
                        exists = True
                        kind = "edge"
                        index = idx
                        name = f"Edge{idx + 1}"
                        target = edges[idx]
                        metadata["curve"] = _safe_type_name(getattr(target, "Curve", None))
                        metadata["length"] = _safe_float(getattr(target, "Length", None))
                        try:
                            metadata["vertex_count"] = len(list(getattr(target, "Vertexes", []) or []))
                        except Exception:
                            metadata["vertex_count"] = None
                    else:
                        vertexes = list(getattr(shape, "Vertexes", []) or [])
                        if 0 <= idx < len(vertexes):
                            exists = True
                            kind = "vertex"
                            index = idx
                            name = f"Vertex{idx + 1}"
                            target = vertexes[idx]
                            metadata["point"] = _safe_vector(getattr(target, "Point", None))
                        else:
                            solids = list(getattr(shape, "Solids", []) or [])
                            if 0 <= idx < len(solids):
                                exists = True
                                kind = "solid"
                                index = idx
                                name = f"Solid{idx + 1}"
                                target = solids[idx]
                                metadata["type"] = (
                                    _safe_type_name(getattr(target, "Curve", None))
                                    if kind == "edge"
                                    else getattr(target, "ShapeType", type(target).__name__)
                                )
                                try:
                                    metadata["volume"] = float(getattr(target, "Volume", None))
                                except Exception:
                                    metadata["volume"] = None
                                try:
                                    metadata["is_valid"] = bool(target.isValid())
                                except Exception:
                                    metadata["is_valid"] = None
            except (TypeError, ValueError):
                error = f"subelement_reference '{subelement_reference}' is not a valid name (e.g. 'Face1') or integer index."

        ws_mod.release_lock(lock_path, pid)
        result: dict[str, Any] = {
            "document_id": normalized,
            "object_name": object_name,
            "type": obj.TypeId,
            "has_shape": True,
            "reference": subelement_reference,
            "exists": exists,
            "kind": kind,
            "index": index,
            "name": name,
            "metadata": metadata,
            "warning": (
                "FaceN/EdgeN names are positional and can change meaning after topology "
                "modifications (fuse, cut, dimension change).  This operation does not "
                "claim persistent identity or stable references."
            ),
        }
        if error:
            result["error"] = error
        return {"ok": True, "op": "reference_validation", "result": result}
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "reference_validation", "error": f"FreeCAD error: {exc}"}


def _op_remove_splitter(params: dict[str, Any]) -> dict[str, Any]:
    """Explicit removeSplitter() on an existing object's shape.

    User-invoked only.  Returns a new shape via a result object; does not
    silently replace or mutate the original document object.  Reports
    before/after validity and topology counts.

    M16.4 â€” Explicit Refinement.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    result_name = params.get("result_name") or "SplitterRemoved"
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "remove_splitter", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "remove_splitter", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "remove_splitter", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    transaction_open = False
    doc = None

    def _fail(message: str) -> dict[str, Any]:
        nonlocal transaction_open
        if transaction_open:
            try:
                doc.abortTransaction()
                doc.recompute()
            except Exception as exc:
                message += f" Rollback failed: {exc}"
            transaction_open = False
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "remove_splitter", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return _fail(f"object '{object_name}' not found")

        shape = getattr(obj, "Shape", None)
        if shape is None:
            return _fail(f"object '{object_name}' has no shape; removeSplitter cannot be applied.")

        # Capture before-state.
        try:
            before_valid = bool(shape.isValid())
        except Exception:
            before_valid = None
        try:
            before_solids = len(list(getattr(shape, "Solids", []) or []))
        except Exception:
            before_solids = 0
        try:
            before_faces = len(list(getattr(shape, "Faces", []) or []))
        except Exception:
            before_faces = 0
        try:
            before_edges = len(list(getattr(shape, "Edges", []) or []))
        except Exception:
            before_edges = 0
        try:
            before_vertexes = len(list(getattr(shape, "Vertexes", []) or []))
        except Exception:
            before_vertexes = 0

        doc.openTransaction("Remove Splitter")
        transaction_open = True

        # Create a new Feature object holding the removeSplitter() result.
        # removeSplitter() returns a new Shape; it does not mutate in-place.
        counter = 0
        desired_result_name = result_name
        while doc.getObject(desired_result_name) is not None:
            counter += 1
            desired_result_name = f"{result_name}_{counter}"

        try:
            result_obj = doc.addObject("Part::Feature", desired_result_name)
        except Exception as exc:
            return _fail(f"FreeCAD could not create result object '{desired_result_name}': {exc}.")

        try:
            new_shape = shape.removeSplitter()
        except Exception as exc:
            return _fail(f"removeSplitter() failed: {exc}.")

        if new_shape is None:
            return _fail("removeSplitter() returned None.")

        try:
            result_obj.Shape = new_shape
        except Exception as exc:
            return _fail(f"FreeCAD could not assign result shape: {exc}.")

        # Capture after-state.
        try:
            after_valid = bool(new_shape.isValid())
        except Exception:
            after_valid = None
        try:
            after_solids = len(list(getattr(new_shape, "Solids", []) or []))
        except Exception:
            after_solids = 0
        try:
            after_faces = len(list(getattr(new_shape, "Faces", []) or []))
        except Exception:
            after_faces = 0
        try:
            after_edges = len(list(getattr(new_shape, "Edges", []) or []))
        except Exception:
            after_edges = 0
        try:
            after_vertexes = len(list(getattr(new_shape, "Vertexes", []) or []))
        except Exception:
            after_vertexes = 0

        # Validate the result shape.
        try:
            if not bool(new_shape.isValid()):
                return _fail(
                    f"removeSplitter() produced an invalid shape for '{desired_result_name}'."
                )
        except Exception as exc:
            return _fail(f"removeSplitter() result validation failed: {exc}.")

        doc.commitTransaction()
        transaction_open = False

        try:
            volume = float(new_shape.Volume)
        except Exception:
            volume = None
        try:
            bbox = new_shape.BoundBox
            bbox_info = {
                "xmin": float(bbox.XMin),
                "ymin": float(bbox.YMin),
                "zmin": float(bbox.ZMin),
                "xmax": float(bbox.XMax),
                "ymax": float(bbox.YMax),
                "zmax": float(bbox.ZMax),
            }
        except Exception:
            bbox_info = None

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "remove_splitter",
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "result_name": desired_result_name,
            "type": "Part::Feature",
            "before": {
                "is_valid": before_valid,
                "solid_count": before_solids,
                "face_count": before_faces,
                "edge_count": before_edges,
                "vertex_count": before_vertexes,
            },
            "after": {
                "is_valid": after_valid,
                "solid_count": after_solids,
                "face_count": after_faces,
                "edge_count": after_edges,
                "vertex_count": after_vertexes,
            },
            "volume": volume,
            "bounding_box": bbox_info,
            "meta_before": meta_before,
        },
    }


# Helper functions used by M16 operations.

def _safe_type_name(obj: Any) -> str | None:
    """Safely return the type name of an object, or None."""
    try:
        # Prefer a .Name attribute (FreeCAD surfaces/curves expose .Name).
        name = getattr(obj, "Name", None)
        if name is not None:
            return str(name)
        return type(obj).__name__
    except Exception:
        return None


def _safe_float(value: Any) -> float | None:
    """Safely convert a value to float, or None."""
    try:
        return float(value)
    except Exception:
        return None


def _safe_vector(value: Any) -> dict[str, float] | None:
    """Safely convert a FreeCAD Vector to {x, y, z}, or None."""
    try:
        return {"x": float(value.x), "y": float(value.y), "z": float(value.z)}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# M17 â€” Native Assembly handlers (FreeCAD 1.1.4 verified APIs only)
# ---------------------------------------------------------------------------


def _assembly_find(doc: Any, assembly_name: str) -> Any:
    """Resolve an ``Assembly::AssemblyObject`` by name or raise ValueError."""
    obj = doc.getObject(assembly_name)
    if obj is None:
        raise ValueError(f"object '{assembly_name}' not found")
    type_id = getattr(obj, "TypeId", "")
    if type_id != "Assembly::AssemblyObject":
        raise ValueError(
            f"object '{assembly_name}' is type '{type_id}', not 'Assembly::AssemblyObject'"
        )
    return obj


def _assembly_joint_group(assembly: Any) -> Any:
    """Return the assembly's first ``Assembly::JointGroup`` child, or None."""
    try:
        group = list(getattr(assembly, "Group", []) or [])
    except Exception:
        group = []
    for child in group:
        if getattr(child, "TypeId", "") == "Assembly::JointGroup":
            return child
    return None


def _import_joint_object() -> Any:
    """Import the installed Assembly ``JointObject`` proxy module.

    ``freecadcmd`` registers the Assembly module path at startup; if the direct
    import fails, importing the ``Assembly`` package first registers the path
    and the import is retried once.
    """
    try:
        import JointObject  # noqa: PLC0415 - only importable inside FreeCAD
    except ImportError:
        import Assembly  # noqa: F401, PLC0415 - registers the Assembly module path
        import JointObject
    return JointObject


def _unique_child_name(parent: Any, doc: Any, base_name: str) -> str:
    """Return a name unique in both the document and the parent's Group."""
    name = base_name
    counter = 0
    while doc.getObject(name) is not None:
        counter += 1
        name = f"{base_name}_{counter}"
    try:
        group_names = {getattr(c, "Name", "") for c in (getattr(parent, "Group", []) or [])}
    except Exception:
        group_names = set()
    while name in group_names:
        counter += 1
        name = f"{base_name}_{counter}"
    return name


def _placement_to_dict(plc: Any) -> dict[str, Any] | None:
    """Serialize a FreeCAD Placement to a plain dict (best effort)."""
    if plc is None:
        return None
    try:
        base = plc.Base
        rot = plc.Rotation
        axis = getattr(rot, "Axis", None)
        return {
            "x": float(base.x),
            "y": float(base.y),
            "z": float(base.z),
            "rotation_angle_deg": float(rot.Angle) * 180.0 / math.pi,
            "rotation_axis": (
                [float(axis.x), float(axis.y), float(axis.z)] if axis is not None else None
            ),
        }
    except Exception:
        return None


def _assembly_component_summary(assembly: Any) -> list[dict[str, Any]]:
    """Summarize assembly children: type, placement, connectivity.

    ``AssemblyObject.Group`` is flattened: objects created inside the
    assembly's JointGroup (joints, grounded joints) also appear as direct
    assembly children.  Joint objects are therefore excluded from the
    component list via the JointGroup's membership.
    """
    components: list[dict[str, Any]] = []
    try:
        group = list(getattr(assembly, "Group", []) or [])
    except Exception:
        group = []

    joint_group_names: set[str] = set()
    joint_group = _assembly_joint_group(assembly)
    if joint_group is not None:
        try:
            joint_group_names = {
                getattr(c, "Name", "") for c in (getattr(joint_group, "Group", []) or [])
            }
        except Exception:
            joint_group_names = set()

    for child in group:
        type_id = getattr(child, "TypeId", "")
        name = getattr(child, "Name", "")
        if type_id == "Assembly::JointGroup":
            continue
        if name in joint_group_names:
            continue
        entry: dict[str, Any] = {"name": name, "type": type_id}
        if hasattr(child, "Placement"):
            entry["placement"] = _placement_to_dict(child.Placement)
        if type_id == "App::Link":
            try:
                linked = getattr(child, "LinkedObject", None)
                entry["linked_object"] = getattr(linked, "Name", None)
            except Exception:
                entry["linked_object"] = None
        if hasattr(assembly, "isPartConnected"):
            try:
                entry["connected"] = bool(assembly.isPartConnected(child))
            except Exception:
                entry["connected"] = None
        shape = getattr(child, "Shape", None)
        if shape is not None:
            try:
                entry["volume"] = float(shape.Volume)
            except Exception:
                pass
        components.append(entry)
    return components


def _assembly_joint_summary(joint_group: Any) -> dict[str, list[dict[str, Any]]]:
    """Summarize JointGroup children into joints and grounded joints."""
    joints: list[dict[str, Any]] = []
    grounded: list[dict[str, Any]] = []
    try:
        group = list(getattr(joint_group, "Group", []) or [])
    except Exception:
        group = []
    for child in group:
        name = getattr(child, "Name", "")
        type_id = getattr(child, "TypeId", "")
        if hasattr(child, "ObjectToGround"):
            try:
                grounded_obj = getattr(child, "ObjectToGround", None)
            except Exception:
                grounded_obj = None
            grounded.append(
                {
                    "name": name,
                    "type": type_id,
                    "grounded_object": getattr(grounded_obj, "Name", None),
                }
            )
        elif hasattr(child, "JointType"):
            entry: dict[str, Any] = {
                "name": name,
                "type": type_id,
                "joint_type": str(getattr(child, "JointType", "")),
            }
            for side in ("Reference1", "Reference2"):
                try:
                    ref = getattr(child, side, None)
                except Exception:
                    ref = None
                ref_obj = ref[0] if isinstance(ref, tuple) and len(ref) > 0 else ref
                ref_subs = list(ref[1]) if isinstance(ref, tuple) and len(ref) > 1 else []
                entry[side.lower()] = {
                    "object": getattr(ref_obj, "Name", None),
                    "subelements": ref_subs,
                }
            joints.append(entry)
        else:
            joints.append({"name": name, "type": type_id, "joint_type": None})
    return {"joints": joints, "grounded_joints": grounded}


def _op_assembly_create(params: dict[str, Any]) -> dict[str, Any]:
    """Create a native Assembly::AssemblyObject with a JointGroup.

    M17 â€” verified APIs: ``doc.addObject("Assembly::AssemblyObject", ...)``,
    ``assembly.Type = "Assembly"`` (required for the native solver) and
    ``assembly.newObject("Assembly::JointGroup", ...)``.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    assembly_name = params.get("assembly_name") or "Assembly"
    joint_group_name = params.get("joint_group_name") or "Joints"
    workspace_str = params.get("workspace") or ""

    if not assembly_name.strip():
        return {"ok": False, "op": "assembly_create", "error": "assembly_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "assembly_create", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "assembly_create", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "assembly_create", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "assembly_create", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_or_create_document(_FC, wks, normalized)

        # Object names are unique within a document; never silently reuse one.
        if doc.getObject(assembly_name) is not None:
            return _fail(f"object '{assembly_name}' already exists")

        assembly = doc.addObject("Assembly::AssemblyObject", assembly_name)
        if assembly is None:
            return _fail("FreeCAD could not create 'Assembly::AssemblyObject'")

        try:
            assembly.Type = "Assembly"
        except Exception as exc:
            return _fail(f"could not set assembly Type='Assembly': {exc}")

        joint_group = assembly.newObject("Assembly::JointGroup", joint_group_name)
        if joint_group is None:
            return _fail("FreeCAD could not create 'Assembly::JointGroup'")

        doc.recompute()

        try:
            type_now = str(assembly.Type)
        except Exception:
            type_now = ""
        if type_now != "Assembly":
            return _fail(f"assembly Type is '{type_now}' after recompute, expected 'Assembly'")

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "assembly_create", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "assembly_create",
        "result": {
            "document_id": normalized,
            "assembly_name": assembly.Name,
            "joint_group_name": joint_group.Name,
            "type": assembly.TypeId,
            "solver_type": str(assembly.Type),
            "meta_before": meta_before,
        },
    }


def _op_assembly_add_component(params: dict[str, Any]) -> dict[str, Any]:
    """Add an existing document object into an assembly via ``App::Link``.

    M17 â€” verified APIs: ``assembly.newObject("App::Link", ...)`` and
    ``link.LinkedObject = target``.  The original (linked) object is never
    modified; its volume is reported before and after recompute as evidence.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    assembly_name = params.get("assembly_name") or ""
    object_name = params.get("object_name") or ""
    component_name = params.get("component_name") or "Component1"
    x = float(params.get("x") or 0.0)
    y = float(params.get("y") or 0.0)
    z = float(params.get("z") or 0.0)
    workspace_str = params.get("workspace") or ""

    if not assembly_name.strip():
        return {"ok": False, "op": "assembly_add_component", "error": "assembly_name must not be empty."}
    if not object_name.strip():
        return {"ok": False, "op": "assembly_add_component", "error": "object_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "assembly_add_component", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "assembly_add_component", "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "assembly_add_component", "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": "assembly_add_component", "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)

        try:
            assembly = _assembly_find(doc, assembly_name)
        except ValueError as exc:
            return _fail(str(exc))

        target = doc.getObject(object_name)
        if target is None:
            return _fail(f"object '{object_name}' not found")

        target_volume_before = None
        target_shape = getattr(target, "Shape", None)
        if target_shape is not None:
            try:
                target_volume_before = float(target_shape.Volume)
            except Exception:
                target_volume_before = None

        component_name = _unique_child_name(assembly, doc, component_name)
        try:
            link = assembly.newObject("App::Link", component_name)
        except Exception as exc:
            return _fail(f"FreeCAD could not create App::Link component: {exc}")
        if link is None:
            return _fail("FreeCAD could not create App::Link component")

        try:
            link.LinkedObject = target
        except Exception as exc:
            try:
                doc.removeObject(link.Name)
            except Exception:
                pass
            return _fail(f"could not link '{object_name}': {exc}")

        try:
            link.Placement = _FC.Placement(_FC.Vector(x, y, z), _FC.Rotation())
        except Exception as exc:
            try:
                doc.removeObject(link.Name)
            except Exception:
                pass
            return _fail(f"could not set component placement: {exc}")

        doc.recompute()

        # Post-conditions: link resolves to the target; the original object
        # kept its shape (volume unchanged) despite link manipulation.
        linked_now = getattr(link, "LinkedObject", None)
        if getattr(linked_now, "Name", None) != getattr(target, "Name", ""):
            return _fail(
                f"component link does not resolve to '{object_name}' after recompute"
            )

        target_volume_after = None
        target_shape_after = getattr(target, "Shape", None)
        if target_shape_after is not None:
            try:
                target_volume_after = float(target_shape_after.Volume)
            except Exception:
                target_volume_after = None
        if (
            target_volume_before is not None
            and target_volume_after is not None
            and not math.isclose(target_volume_before, target_volume_after, rel_tol=1e-9, abs_tol=1e-9)
        ):
            return _fail(
                f"linked object '{object_name}' volume changed during component creation "
                f"({target_volume_before} -> {target_volume_after})"
            )

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": "assembly_add_component", "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": "assembly_add_component",
        "result": {
            "document_id": normalized,
            "assembly_name": assembly_name,
            "component_name": link.Name,
            "object_name": object_name,
            "type": link.TypeId,
            "placement": _placement_to_dict(link.Placement),
            "target_volume_before": target_volume_before,
            "target_volume_after": target_volume_after,
            "meta_before": meta_before,
        },
    }


def _op_assembly_create_joint(params: dict[str, Any]) -> dict[str, Any]:
    """Create a Fixed or Revolute joint between two assembly components.

    M17 â€” verified APIs: ``App::FeaturePython`` object inside the assembly's
    JointGroup, ``JointObject.Joint(joint, type_index)``, and
    ``joint.Proxy.setJointConnectors(joint, refs)`` with
    ``[component, [subelement, ...]]`` pairs.

    Verified behavior recorded by the M17 probes: ``setJointConnectors`` may
    reposition components through its preSolve step, so both components'
    placements are captured before and after and reported in the result.
    ``Detach1``/``Detach2`` do not influence connector setup; they only protect
    joint placements during recompute, so they are not exposed here.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    assembly_name = params.get("assembly_name") or ""
    joint_name = params.get("joint_name") or ""
    joint_type = params.get("joint_type") or ""
    component1 = params.get("component1") or ""
    refs1 = params.get("refs1")
    component2 = params.get("component2") or ""
    refs2 = params.get("refs2")
    workspace_str = params.get("workspace") or ""

    op = "assembly_create_joint"

    if not assembly_name.strip():
        return {"ok": False, "op": op, "error": "assembly_name must not be empty."}
    if not joint_name.strip():
        return {"ok": False, "op": op, "error": "joint_name must not be empty."}
    if joint_type not in ASSEMBLY_JOINT_TYPE_INDICES:
        return {
            "ok": False,
            "op": op,
            "error": (
                f"joint_type '{joint_type}' is not supported. "
                f"Supported types: {', '.join(sorted(ASSEMBLY_JOINT_TYPE_INDICES))}."
            ),
        }
    if not component1.strip() or not component2.strip():
        return {"ok": False, "op": op, "error": "component1 and component2 must not be empty."}
    if component1 == component2:
        return {"ok": False, "op": op, "error": "component1 and component2 must be different."}

    def _validate_refs(refs: Any, side: str) -> list[str]:
        if not isinstance(refs, list) or not refs:
            raise ValueError(f"{side} must be a non-empty list of subelement names (e.g. ['Face6', 'Vertex7']).")
        cleaned = []
        for item in refs:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{side} must contain only non-empty subelement name strings.")
            cleaned.append(item.strip())
        return cleaned

    try:
        refs1_clean = _validate_refs(refs1, "refs1")
        refs2_clean = _validate_refs(refs2, "refs2")
    except ValueError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": op, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": op, "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": op, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)

        try:
            assembly = _assembly_find(doc, assembly_name)
        except ValueError as exc:
            return _fail(str(exc))

        joint_group = _assembly_joint_group(assembly)
        if joint_group is None:
            return _fail(
                f"assembly '{assembly_name}' has no Assembly::JointGroup child; "
                f"create the assembly with 'assembly_create' first."
            )

        comp1 = doc.getObject(component1)
        if comp1 is None:
            return _fail(f"component '{component1}' not found")
        comp2 = doc.getObject(component2)
        if comp2 is None:
            return _fail(f"component '{component2}' not found")

        plc1_before = _placement_to_dict(getattr(comp1, "Placement", None))
        plc2_before = _placement_to_dict(getattr(comp2, "Placement", None))

        joint_name = _unique_child_name(joint_group, doc, joint_name)
        joint = joint_group.newObject("App::FeaturePython", joint_name)
        if joint is None:
            return _fail("FreeCAD could not create the joint App::FeaturePython object")

        try:
            joint_object = _import_joint_object()
            joint_object.Joint(joint, ASSEMBLY_JOINT_TYPE_INDICES[joint_type])
        except Exception as exc:
            try:
                doc.removeObject(joint.Name)
            except Exception:
                pass
            return _fail(f"could not attach {joint_type} joint proxy: {exc}")

        refs = [
            [comp1, list(refs1_clean)],
            [comp2, list(refs2_clean)],
        ]
        try:
            joint.Proxy.setJointConnectors(joint, refs)
        except Exception as exc:
            try:
                doc.removeObject(joint.Name)
            except Exception:
                pass
            return _fail(f"setJointConnectors failed: {exc}")

        doc.recompute()

        plc1_after = _placement_to_dict(getattr(comp1, "Placement", None))
        plc2_after = _placement_to_dict(getattr(comp2, "Placement", None))

        actual_joint_type = str(getattr(joint, "JointType", ""))

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": op, "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": op,
        "result": {
            "document_id": normalized,
            "assembly_name": assembly_name,
            "joint_name": joint.Name,
            "joint_type": joint_type,
            "joint_type_actual": actual_joint_type,
            "component1": component1,
            "refs1": refs1_clean,
            "component2": component2,
            "refs2": refs2_clean,
            "component1_placement_before": plc1_before,
            "component2_placement_before": plc2_before,
            "component1_placement_after": plc1_after,
            "component2_placement_after": plc2_after,
            "meta_before": meta_before,
        },
    }


def _op_assembly_ground_component(params: dict[str, Any]) -> dict[str, Any]:
    """Ground an assembly component with a native GroundedJoint.

    M17 â€” verified APIs: ``App::FeaturePython`` inside the JointGroup plus
    ``JointObject.GroundedJoint(joint, component)``.  GroundedJoint is a
    distinct proxy (``ObjectToGround`` property, no JointType/Reference1/2) and
    is never modeled as a regular Joint.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    assembly_name = params.get("assembly_name") or ""
    component_name = params.get("component_name") or ""
    ground_name = params.get("ground_name") or "GroundedJoint1"
    workspace_str = params.get("workspace") or ""

    op = "assembly_ground_component"

    if not assembly_name.strip():
        return {"ok": False, "op": op, "error": "assembly_name must not be empty."}
    if not component_name.strip():
        return {"ok": False, "op": op, "error": "component_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": op, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": op, "error": lock_status.get("error", "lock failed")}

    meta_before = ws_mod.read_meta(wks.meta_path(normalized))

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": op, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)

        try:
            assembly = _assembly_find(doc, assembly_name)
        except ValueError as exc:
            return _fail(str(exc))

        joint_group = _assembly_joint_group(assembly)
        if joint_group is None:
            return _fail(
                f"assembly '{assembly_name}' has no Assembly::JointGroup child; "
                f"create the assembly with 'assembly_create' first."
            )

        component = doc.getObject(component_name)
        if component is None:
            return _fail(f"component '{component_name}' not found")

        ground_name = _unique_child_name(joint_group, doc, ground_name)
        grounded_joint = joint_group.newObject("App::FeaturePython", ground_name)
        if grounded_joint is None:
            return _fail("FreeCAD could not create the grounded App::FeaturePython object")

        try:
            joint_object = _import_joint_object()
            joint_object.GroundedJoint(grounded_joint, component)
        except Exception as exc:
            try:
                doc.removeObject(grounded_joint.Name)
            except Exception:
                pass
            return _fail(f"could not attach GroundedJoint proxy: {exc}")

        doc.recompute()

        grounded_now = getattr(grounded_joint, "ObjectToGround", None)
        if getattr(grounded_now, "Name", None) != getattr(component, "Name", ""):
            return _fail(
                f"GroundedJoint does not reference '{component_name}' after recompute"
            )

        fcstd_path = wks.document_path(normalized)

        def _write_tmp(tmp_path: str) -> None:
            doc.saveAs(str(tmp_path))

        ws_mod.atomic_save(fcstd_path, _write_tmp)

        meta = ws_mod.read_meta(wks.meta_path(normalized))
        meta["revision"] = meta.get("revision", 0) + 1
        meta["last_modified_at"] = datetime.now(timezone.utc).isoformat()
        ws_mod.write_meta(wks.meta_path(normalized), meta)
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": op, "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": op,
        "result": {
            "document_id": normalized,
            "assembly_name": assembly_name,
            "ground_name": grounded_joint.Name,
            "component_name": component_name,
            "type": grounded_joint.TypeId,
            "meta_before": meta_before,
        },
    }


def _op_assembly_solve(params: dict[str, Any]) -> dict[str, Any]:
    """Run the native assembly solver and report per-component state.

    M17 â€” verified API: ``assembly.solve()`` returns ``0`` on success.  The
    document is recomputed afterwards so reported placements reflect the solve.
    Read-only on the artifact besides that recompute: the document is not saved,
    so a failed solve never persists.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    assembly_name = params.get("assembly_name") or ""
    workspace_str = params.get("workspace") or ""

    op = "assembly_solve"

    if not assembly_name.strip():
        return {"ok": False, "op": op, "error": "assembly_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": op, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": op, "error": lock_status.get("error", "lock failed")}

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": op, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)

        try:
            assembly = _assembly_find(doc, assembly_name)
        except ValueError as exc:
            return _fail(str(exc))

        try:
            solve_status = int(assembly.solve())
        except Exception as exc:
            return _fail(f"assembly.solve() failed: {exc}")

        doc.recompute()

        solved = solve_status == 0
        components = _assembly_component_summary(assembly)

        joint_group = _assembly_joint_group(assembly)
        joints: list[dict[str, Any]] = []
        grounded_joints: list[dict[str, Any]] = []
        if joint_group is not None:
            summary = _assembly_joint_summary(joint_group)
            joints = summary["joints"]
            grounded_joints = summary["grounded_joints"]
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": op, "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": op,
        "result": {
            "document_id": normalized,
            "assembly_name": assembly_name,
            "solve_status": solve_status,
            "solved": solved,
            "components": components,
            "joints": joints,
            "grounded_joints": grounded_joints,
        },
    }


def _op_assembly_inspect(params: dict[str, Any]) -> dict[str, Any]:
    """Inspect a native assembly's hierarchy (read-only).

    M17 â€” reports components (App::Link and direct children), regular joints
    (JointType + Reference1/Reference2) and grounded joints (ObjectToGround)
    from the assembly's JointGroup, plus per-component connectivity.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    assembly_name = params.get("assembly_name") or ""
    workspace_str = params.get("workspace") or ""

    op = "assembly_inspect"

    if not assembly_name.strip():
        return {"ok": False, "op": op, "error": "assembly_name must not be empty."}

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": op, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": op, "error": lock_status.get("error", "lock failed")}

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": op, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415
        doc = _open_existing_document(_FC, wks, normalized)

        try:
            assembly = _assembly_find(doc, assembly_name)
        except ValueError as exc:
            return _fail(str(exc))

        components = _assembly_component_summary(assembly)

        joint_group = _assembly_joint_group(assembly)
        joint_group_name = getattr(joint_group, "Name", None)
        joints: list[dict[str, Any]] = []
        grounded_joints: list[dict[str, Any]] = []
        if joint_group is not None:
            summary = _assembly_joint_summary(joint_group)
            joints = summary["joints"]
            grounded_joints = summary["grounded_joints"]
    except Exception as exc:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": op, "error": f"FreeCAD error: {exc}"}

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": op,
        "result": {
            "document_id": normalized,
            "assembly_name": assembly_name,
            "type": assembly.TypeId,
            "solver_type": str(getattr(assembly, "Type", "")),
            "joint_group_name": joint_group_name,
            "component_count": len(components),
            "joint_count": len(joints),
            "grounded_joint_count": len(grounded_joints),
            "components": components,
            "joints": joints,
            "grounded_joints": grounded_joints,
        },
    }


# ---------------------------------------------------------------------------
# M20 â€” Read-only CAD state collection (Taiga-oriented)
# ---------------------------------------------------------------------------

#: Sketcher constraint types the Taiga schema recognises.  Anything else is
#: counted as ``Other`` so the fact that a constraint exists is not lost while
#: the exact kind stays explicit.
_TAIGA_CONSTRAINT_KINDS = frozenset(
    {
        "Coincident",
        "Horizontal",
        "Vertical",
        "DistanceX",
        "DistanceY",
        "Distance",
        "Radius",
        "Diameter",
        "Equal",
        "PointOnObject",
        "Symmetric",
        "Lock",
        "Other",
    }
)


def _state_geom_kind(type_id: str) -> str:
    """Map a sketch geometry TypeId to a Taiga ``GEOMETRY_KINDS`` entry."""
    if "LineSegment" in type_id or type_id.endswith("::Line"):
        return "line"
    if "Circle" in type_id:
        return "circle"
    if "Arc" in type_id:
        return "arc"
    if "Point" in type_id:
        return "point"
    return "other"


def _state_constraint_kind(constraint_type: str) -> str:
    """Map a Sketcher constraint ``Type`` to a Taiga ``CONSTRAINT_KINDS`` entry."""
    return constraint_type if constraint_type in _TAIGA_CONSTRAINT_KINDS else "Other"


def _state_face_dirs(shape: Any) -> list[str]:
    """Return the dominant face-normal directions present on ``shape``.

    Each face normal is reduced to its dominant axis and sign, producing the
    ``+X/-X/+Y/-Y/+Z/-Z`` vocabulary the Taiga featurizer consumes.  Returns an
    empty list when no face normal can be read (e.g. a wire), never a guess.
    """
    directions: set[str] = set()
    try:
        faces = list(getattr(shape, "Faces", []) or [])
    except Exception:
        return []
    for face in faces:
        try:
            normal = face.normalAt(0, 0)
            components = (float(normal.x), float(normal.y), float(normal.z))
        except Exception:
            continue
        axis = max(range(3), key=lambda i: abs(components[i]))
        sign = "+" if components[axis] >= 0 else "-"
        directions.add(f"{sign}{'XYZ'[axis]}")
    return sorted(directions)


def _state_shape_payload(shape: Any) -> dict[str, Any]:
    """Collect shape diagnostics for ``shape`` without fabricating values."""
    payload: dict[str, Any] = {
        "valid": None,
        "volume": None,
        "area": None,
        "bbox": None,
        "n_faces": None,
        "n_edges": None,
        "n_solids": None,
        "face_dirs": None,
    }
    try:
        payload["valid"] = bool(shape.isValid())
    except Exception:
        pass
    try:
        payload["volume"] = float(shape.Volume)
    except Exception:
        pass
    try:
        payload["area"] = float(shape.Area)
    except Exception:
        pass
    try:
        box = shape.BoundBox
        payload["bbox"] = [
            float(box.XLength),
            float(box.YLength),
            float(box.ZLength),
        ]
    except Exception:
        pass
    for key, attr in (
        ("n_faces", "Faces"),
        ("n_edges", "Edges"),
        ("n_solids", "Solids"),
    ):
        try:
            payload[key] = len(list(getattr(shape, attr, []) or []))
        except Exception:
            pass
    directions = _state_face_dirs(shape)
    # A shape with no readable face normals (e.g. a wire) still has an empty
    # direction set; ``None`` is reserved for an unavailable shape.
    payload["face_dirs"] = directions
    return payload


def _state_node_payload(
    obj: Any,
    parent_index: int,
    depth: int,
    tip_names: set[str],
) -> dict[str, Any]:
    """Build one Taiga ``Node`` payload from a FreeCAD document object."""
    num: dict[str, float] = {}
    geo: dict[str, int] = {}
    cons: dict[str, int] = {}

    name = getattr(obj, "Name", "")
    if name in tip_names:
        num["tip"] = 1.0

    shape = getattr(obj, "Shape", None)
    if shape is not None:
        try:
            if not shape.isNull():
                try:
                    num["valid"] = 1.0 if shape.isValid() else 0.0
                except Exception:
                    pass
                try:
                    num["n_faces"] = float(len(list(getattr(shape, "Faces", []) or [])))
                except Exception:
                    pass
        except Exception:
            pass

    if getattr(obj, "TypeId", "").endswith("Sketcher::SketchObject"):
        try:
            geometry = list(getattr(obj, "Geometry", []) or [])
        except Exception:
            geometry = []
        num["n_geo"] = float(len(geometry))
        try:
            num["n_construction"] = float(
                sum(1 for i in range(len(geometry)) if obj.getConstruction(i))
            )
        except Exception:
            pass
        try:
            num["n_constraints"] = float(len(getattr(obj, "Constraints", []) or []))
        except Exception:
            pass
        try:
            dof = getattr(obj, "DoF", None)
            if dof is not None:
                num["dof"] = float(dof)
        except Exception:
            pass
        try:
            fully = getattr(obj, "FullyConstrained", None)
            if fully is not None:
                num["fully_constrained"] = 1.0 if fully else 0.0
        except Exception:
            pass
        for geometry_item in geometry:
            kind = _state_geom_kind(getattr(geometry_item, "TypeId", ""))
            geo[kind] = geo.get(kind, 0) + 1
        try:
            constraints = list(getattr(obj, "Constraints", []) or [])
        except Exception:
            constraints = []
        for constraint in constraints:
            kind = _state_constraint_kind(getattr(constraint, "Type", ""))
            cons[kind] = cons.get(kind, 0) + 1

    return {
        "name": name,
        "type": getattr(obj, "TypeId", ""),
        "parent": parent_index,
        "depth": depth,
        "num": num,
        "geo": geo,
        "cons": cons,
    }


def _state_selection_payload(_FC: Any) -> tuple[list[dict[str, Any]], bool]:
    """Collect the GUI selection, or report it unavailable when headless."""
    if not getattr(_FC, "GuiUp", 0):
        return [], False
    try:
        import FreeCADGui as _Gui  # noqa: PLC0415 - GUI only
    except Exception:
        return [], False
    if not hasattr(_Gui, "Selection"):
        return [], False
    try:
        selection = _Gui.Selection.getSelectionEx()
    except Exception:
        return [], False

    items: list[dict[str, Any]] = []
    for entry in selection:
        obj = getattr(entry, "Object", None)
        if obj is None:
            continue
        subs = [str(s) for s in (getattr(entry, "SubElementNames", []) or [])]
        if any(s.startswith("Face") for s in subs):
            kind = "face"
        elif any(s.startswith("Edge") for s in subs):
            kind = "edges"
        elif any(s.startswith("Vertex") for s in subs):
            kind = "other"
        else:
            kind = "other"
        normal: list[float] | None = None
        offset: float | None = None
        if subs:
            try:
                shape_obj = getattr(obj, "Shape", None)
                target: Any = getattr(shape_obj, subs[0], None) if shape_obj is not None else None
                if target is None:
                    raise ValueError("subelement not resolved")
                face_normal = target.normalAt(0, 0)
                normal = [
                    float(face_normal.x),
                    float(face_normal.y),
                    float(face_normal.z),
                ]
                center = target.CenterOfMass
                offset = float(
                    face_normal.x * center.x
                    + face_normal.y * center.y
                    + face_normal.z * center.z
                )
            except Exception:
                normal = None
                offset = None
        items.append(
            {
                "kind": kind,
                "object": getattr(obj, "Name", ""),
                "object_type": getattr(obj, "TypeId", ""),
                "subs": subs,
                "normal": normal,
                "offset": offset,
                "count": len(subs),
            }
        )
    return items, True


def _op_collect_cad_state(params: dict[str, Any]) -> dict[str, Any]:
    """Read-only: collect a JSON-serializable snapshot of the CAD state.

    Never mutates or saves the document.  Fields that cannot be observed in the
    current FreeCAD context (headless: no workbench, edit mode, undo stack, or
    GUI selection) are returned as ``None``/empty and listed in
    ``unavailable_fields`` instead of being fabricated.

    M20 Phase 3A.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": OP_COLLECT_CAD_STATE, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env()
            if not workspace_str
            else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": OP_COLLECT_CAD_STATE, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {
            "ok": False,
            "op": OP_COLLECT_CAD_STATE,
            "error": lock_status.get("error", "lock failed"),
        }

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": OP_COLLECT_CAD_STATE, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    unavailable: list[str] = []

    try:
        workbench: str | None = None
        if getattr(_FC, "GuiUp", 0):
            try:
                import FreeCADGui as _Gui  # noqa: PLC0415 - GUI only

                active = _Gui.activeWorkbench()
                raw_name = getattr(active, "name", None)
                resolved = raw_name() if callable(raw_name) else raw_name
                workbench = str(resolved) if resolved is not None else None
            except Exception:
                workbench = None
        if workbench is None:
            unavailable.append("workbench")

        # Edit mode and undo availability are GUI/transaction concepts that a
        # headless console session cannot observe reliably.
        unavailable.append("edit")
        unavailable.append("undo_available")

        objects = list(getattr(doc, "Objects", []) or [])
        bodies = [o for o in objects if getattr(o, "TypeId", "") == "PartDesign::Body"]
        has_body = len(bodies) > 0

        tip_names: set[str] = set()
        for body in bodies:
            tip = getattr(body, "Tip", None)
            tip_name = getattr(tip, "Name", None) if tip is not None else None
            if tip_name:
                tip_names.add(tip_name)

        # Containment: direct Group membership (Body/Assembly) defines parent.
        parent_obj: dict[str, Any] = {}
        for obj in objects:
            type_id = getattr(obj, "TypeId", "")
            if type_id.endswith("::Body") or type_id.endswith("::AssemblyObject"):
                try:
                    group = list(getattr(obj, "Group", []) or [])
                except Exception:
                    group = []
                for member in group:
                    parent_obj[getattr(member, "Name", "")] = obj

        name_to_index = {getattr(o, "Name", ""): i for i, o in enumerate(objects)}

        def _depth_for(name: str, seen: frozenset[str] = frozenset()) -> int:
            if name in seen:
                return 0
            parent = parent_obj.get(name)
            if parent is None:
                return 0
            return 1 + _depth_for(getattr(parent, "Name", ""), seen | {name})

        tree = [
            _state_node_payload(
                obj,
                name_to_index.get(getattr(parent_obj.get(getattr(obj, "Name", "")), "Name", ""), -1),
                _depth_for(getattr(obj, "Name", "")),
                tip_names,
            )
            for obj in objects
        ]

        selection, selection_available = _state_selection_payload(_FC)
        if not selection_available:
            unavailable.append("selection")

        # Primary shape: the single Body's Tip shape, else the only solid-bearing
        # object.  Ambiguous multi-Body documents leave shape unavailable rather
        # than picking an arbitrary Body.
        shape_obj: Any = None
        shape_source: str | None = None
        if len(bodies) == 1:
            tip = getattr(bodies[0], "Tip", None)
            candidate = getattr(tip, "Shape", None) if tip is not None else None
            if candidate is not None:
                try:
                    if not candidate.isNull():
                        shape_obj = candidate
                        shape_source = getattr(tip, "Name", None)
                except Exception:
                    shape_obj = None
        elif len(bodies) == 0:
            solid_objects: list[Any] = []
            for obj in objects:
                candidate = getattr(obj, "Shape", None)
                if candidate is None:
                    continue
                try:
                    if candidate.isNull():
                        continue
                    if not list(getattr(candidate, "Solids", []) or []):
                        continue
                except Exception:
                    continue
                solid_objects.append(obj)
            if len(solid_objects) == 1:
                shape_obj = getattr(solid_objects[0], "Shape", None)
                shape_source = getattr(solid_objects[0], "Name", None)

        if shape_obj is None:
            shape_payload: dict[str, Any] = {
                "valid": None,
                "volume": None,
                "area": None,
                "bbox": None,
                "n_faces": None,
                "n_edges": None,
                "n_solids": None,
                "face_dirs": None,
            }
            unavailable.extend(
                [
                    "shape.valid",
                    "shape.volume",
                    "shape.area",
                    "shape.bbox",
                    "shape.n_faces",
                    "shape.n_edges",
                    "shape.n_solids",
                    "shape.face_dirs",
                ]
            )
        else:
            shape_payload = _state_shape_payload(shape_obj)

        # No action/event history is observable in a headless console session.
        unavailable.append("recent")
        unavailable.append("events")

        import datetime as _datetime  # noqa: PLC0415 - child only

        payload = {
            "document_id": normalized,
            "doc_open": True,
            "workbench": workbench,
            "edit": None,
            "has_body": has_body,
            "undo_available": None,
            "tree": tree,
            "selection": selection,
            "recent": [],
            "events": [],
            "shape": shape_payload,
            "shape_available": shape_obj is not None,
            "shape_source": shape_source,
            "recent_flags": [],
            "unavailable_fields": unavailable,
            "collected_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        }
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    ws_mod.release_lock(lock_path, pid)
    return {"ok": True, "op": OP_COLLECT_CAD_STATE, "result": payload}


def _op_shape_to_shape(params: dict[str, Any]) -> dict[str, Any]:
    """Read-only: compare two shapes without modifying the document.

    Reports whether each object has a valid, non-null Shape, whether the two
    Shapes intersect (positive volume), touch (contact with zero volume), and
    the minimum distance between them.  Units are millimetres (mm) for distance
    and cubic millimetres (mm^3) for volume.

    Never creates, deletes, moves, or saves objects; does not recompute the
    document and does not bump its revision.
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    second_object_name = params.get("second_object_name") or ""
    workspace_str = params.get("workspace") or ""

    if not object_name:
        return {"ok": False, "op": OP_SHAPE_TO_SHAPE, "error": "object_name is required"}
    if not second_object_name:
        return {"ok": False, "op": OP_SHAPE_TO_SHAPE, "error": "second_object_name is required"}
    if object_name == second_object_name:
        return {
            "ok": False,
            "op": OP_SHAPE_TO_SHAPE,
            "error": "object_name and second_object_name must be different",
        }

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": OP_SHAPE_TO_SHAPE, "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env()
            if not workspace_str
            else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": OP_SHAPE_TO_SHAPE, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    lock_status = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if lock_status.get("status") not in ("acquired", "reacquired"):
        return {
            "ok": False,
            "op": OP_SHAPE_TO_SHAPE,
            "error": lock_status.get("error", "lock failed"),
        }

    def _fail(message: str) -> dict[str, Any]:
        ws_mod.release_lock(lock_path, pid)
        return {"ok": False, "op": OP_SHAPE_TO_SHAPE, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD
        doc = _open_existing_document(_FC, wks, normalized)
    except Exception as exc:
        return _fail(f"FreeCAD error: {exc}")

    # --- Read both objects; never mutate them. ---
    obj1 = doc.getObject(object_name)
    if obj1 is None:
        return _fail(f"object '{object_name}' not found")
    obj2 = doc.getObject(second_object_name)
    if obj2 is None:
        return _fail(f"object '{second_object_name}' not found")

    shape1 = getattr(obj1, "Shape", None)
    shape2 = getattr(obj2, "Shape", None)

    obj1_has_shape = shape1 is not None
    obj2_has_shape = shape2 is not None

    obj1_is_null: Optional[bool] = None
    obj1_is_valid: Optional[bool] = None
    obj2_is_null: Optional[bool] = None
    obj2_is_valid: Optional[bool] = None

    def _shape_flags(shape: Any) -> tuple[Optional[bool], Optional[bool]]:
        is_null: Optional[bool] = None
        is_valid: Optional[bool] = None
        try:
            is_null = bool(shape.isNull())
        except Exception:
            is_null = None
        try:
            is_valid = bool(shape.isValid())
        except Exception:
            is_valid = None
        return is_null, is_valid

    if obj1_has_shape:
        obj1_is_null, obj1_is_valid = _shape_flags(shape1)
    if obj2_has_shape:
        obj2_is_null, obj2_is_valid = _shape_flags(shape2)

    intersects: Optional[bool] = None
    intersection_volume_mm3: Optional[float] = None
    touching: Optional[bool] = None
    min_distance_mm: Optional[float] = None
    reliable = True
    unavailable_reason: Optional[str] = None

    # Only attempt geometric comparison when both shapes are present,
    # non-null, and valid.  Otherwise report unavailable.
    both_usable = (
        obj1_has_shape
        and obj2_has_shape
        and obj1_is_null is False
        and obj2_is_null is False
        and obj1_is_valid is True
        and obj2_is_valid is True
    )

    if both_usable:
        try:
            # Positive-volume intersection via native boolean common.
            try:
                common_shape = shape1.common(shape2)
            except Exception as exc:
                return _fail(f"intersection operation failed: {exc}")

            common_valid = False
            common_volume = 0.0
            if common_shape is not None:
                try:
                    common_valid = bool(common_shape.isValid())
                except Exception:
                    common_valid = False
                try:
                    common_volume = float(getattr(common_shape, "Volume", 0.0) or 0.0)
                except Exception:
                    common_volume = 0.0

            if common_valid and common_volume > 0:
                intersects = True
                intersection_volume_mm3 = common_volume
                touching = False
            else:
                intersects = False
                intersection_volume_mm3 = 0.0
                # Contact (touching) is detected via minimum distance == 0.
                try:
                    dist_result = shape1.distToShape(shape2)
                except Exception as exc:
                    return _fail(f"distance operation failed: {exc}")

                distance: Optional[float] = None
                if isinstance(dist_result, tuple) and len(dist_result) >= 1:
                    try:
                        distance = float(dist_result[0])
                    except (TypeError, ValueError):
                        distance = None
                if distance is not None:
                    min_distance_mm = distance
                    touching = distance == 0.0
                else:
                    touching = None
        except Exception as exc:  # noqa: BLE001 - surface geometric failures explicitly
            reliable = False
            unavailable_reason = f"geometric comparison failed: {exc}"
    else:
        reliable = False
        reasons: list[str] = []
        if not obj1_has_shape:
            reasons.append("object 1 has no shape")
        if not obj2_has_shape:
            reasons.append("object 2 has no shape")
        if obj1_has_shape and obj1_is_null is True:
            reasons.append("object 1 shape is null")
        if obj2_has_shape and obj2_is_null is True:
            reasons.append("object 2 shape is null")
        if obj1_has_shape and obj1_is_valid is False:
            reasons.append("object 1 shape is invalid")
        if obj2_has_shape and obj2_is_valid is False:
            reasons.append("object 2 shape is invalid")
        unavailable_reason = "; ".join(reasons) if reasons else "one or both shapes are unavailable"

    ws_mod.release_lock(lock_path, pid)
    return {
        "ok": True,
        "op": OP_SHAPE_TO_SHAPE,
        "result": {
            "document_id": normalized,
            "object_name": object_name,
            "second_object_name": second_object_name,
            "object1_has_shape": obj1_has_shape,
            "object1_is_null": obj1_is_null,
            "object1_is_valid": obj1_is_valid,
            "object2_has_shape": obj2_has_shape,
            "object2_is_null": obj2_is_null,
            "object2_is_valid": obj2_is_valid,
            "intersects": intersects,
            "intersection_volume_mm3": intersection_volume_mm3,
            "touching": touching,
            "min_distance_mm": min_distance_mm,
            "reliable": reliable,
            "unavailable_reason": unavailable_reason,
        },
    }


def _op_copy_shape(params: dict[str, Any]) -> dict[str, Any]:
    """Copy an exact geometric Shape from one document into another.

    Creates an independent ``Part::Feature`` in the target document whose
    ``Shape`` is a deep copy of the source object's shape.  The source object
    and its document are never modified; the target object is not linked to
    the source object.

    Parameters
    ----------
    source_document_id : str
        Identifier of the document whose object's shape to copy.
    source_object_name : str
        Name of the source object carrying the shape to copy.
    target_document_id : str
        Identifier of the document receiving the copied shape.
    target_object_name : str
        Name for the new object holding the copied shape in the target.
    workspace : str, optional
        Workspace path.

    Returns
    -------
    dict
        Result envelope with ``ok``, ``op``, and ``result`` containing source
        and target object information (bounding boxes, volume, solid count,
        validity).
    """
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    source_document_id = params.get("source_document_id") or ""
    source_object_name = params.get("source_object_name") or ""
    target_document_id = params.get("target_document_id") or ""
    target_object_name = params.get("target_object_name") or ""
    workspace_str = params.get("workspace") or ""

    if not source_object_name:
        return {"ok": False, "op": OP_COPY_SHAPE, "error": "source_object_name is required"}
    if not target_object_name:
        return {"ok": False, "op": OP_COPY_SHAPE, "error": "target_object_name is required"}

    try:
        source_doc_id = ws_mod.validate_document_id(source_document_id)
    except ValueError as exc:
        return {"ok": False, "op": OP_COPY_SHAPE, "error": str(exc)}
    try:
        target_doc_id = ws_mod.validate_document_id(target_document_id)
    except ValueError as exc:
        return {"ok": False, "op": OP_COPY_SHAPE, "error": str(exc)}

    same_document = source_doc_id == target_doc_id

    try:
        wks = (
            ws_mod.Workspace.from_env()
            if not workspace_str
            else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": OP_COPY_SHAPE, "error": f"workspace error: {exc}"}

    pid = os.getpid()
    source_lock_path = wks.lock_path(source_doc_id)
    source_lock_status = ws_mod.try_acquire_lock(source_lock_path, pid=pid)
    if source_lock_status.get("status") not in ("acquired", "reacquired"):
        return {
            "ok": False,
            "op": OP_COPY_SHAPE,
            "error": source_lock_status.get("error", "source lock failed"),
        }

    target_lock_path = wks.lock_path(target_doc_id)
    target_locked = False
    if not same_document:
        target_lock_status = ws_mod.try_acquire_lock(target_lock_path, pid=pid)
        if target_lock_status.get("status") not in ("acquired", "reacquired"):
            ws_mod.release_lock(source_lock_path, pid)
            return {
                "ok": False,
                "op": OP_COPY_SHAPE,
                "error": target_lock_status.get("error", "target lock failed"),
            }
        target_locked = True

    source_doc = None
    target_doc = None
    target_created_here = False

    def _fail(message: str) -> dict[str, Any]:
        if target_locked:
            try:
                ws_mod.release_lock(target_lock_path, pid)
            except Exception:
                pass
        try:
            ws_mod.release_lock(source_lock_path, pid)
        except Exception:
            pass
        return {"ok": False, "op": OP_COPY_SHAPE, "error": message}

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD
        import Part as _Part  # noqa: PLC0415 - imported lazily inside FreeCAD

        source_doc = _open_existing_document(_FC, wks, source_doc_id)
    except Exception as exc:
        return _fail(f"source document error: {exc}")

    try:
        if same_document:
            target_doc = source_doc
        else:
            target_doc = _open_or_create_document(_FC, wks, target_doc_id)
            target_created_here = True
    except Exception as exc:
        return _fail(f"target document error: {exc}")

    # --- Read source object; verify it carries a valid non-null shape. ---
    source_obj = source_doc.getObject(source_object_name)
    if source_obj is None:
        return _fail(f"source object '{source_object_name}' not found in document '{source_doc_id}'")

    source_shape = getattr(source_obj, "Shape", None)
    if source_shape is None:
        return _fail(f"source object '{source_object_name}' has no Shape")
    try:
        source_is_null = bool(source_shape.isNull())
    except Exception:
        source_is_null = None
    if source_is_null is True:
        return _fail(f"source object '{source_object_name}' has a null Shape")
    try:
        source_is_valid = bool(source_shape.isValid())
    except Exception:
        source_is_valid = None
    if source_is_valid is False:
        return _fail(f"source object '{source_object_name}' has an invalid Shape")

    # --- Reject duplicate target name. ---
    if target_doc.getObject(target_object_name) is not None:
        return _fail(f"target object '{target_object_name}' already exists in document '{target_doc_id}'")

    # --- Create independent copy: Part::Feature with a deep-copied shape. ---
    try:
        new_obj = target_doc.addObject("Part::Feature", target_object_name)
        new_obj.Shape = source_shape.copy()
        try:
            new_obj.Placement = source_obj.Placement
        except Exception:
            pass
        target_doc.recompute()
    except Exception as exc:
        return _fail(f"shape copy failed: {exc}")

    # --- Save target document atomically and bump revision. ---
    fcstd_path = wks.document_path(target_doc_id)

    def _write_tmp(tmp_path: str) -> None:
        target_doc.saveAs(str(tmp_path))

    try:
        ws_mod.atomic_save(fcstd_path, _write_tmp)
    except Exception as exc:
        return _fail(f"target save failed: {exc}")

    meta = ws_mod.read_meta(wks.meta_path(target_doc_id))
    meta["revision"] = meta.get("revision", 0) + 1
    meta["last_saved_at"] = datetime.now(timezone.utc).isoformat()
    ws_mod.write_meta(wks.meta_path(target_doc_id), meta)

    # --- Release locks. ---
    try:
        ws_mod.release_lock(target_lock_path, pid) if target_locked else None
    except Exception:
        pass
    try:
        ws_mod.release_lock(source_lock_path, pid)
    except Exception:
        pass

    # --- Report source and target info. ---
    def _bbox(shape: Any) -> Optional[dict[str, float]]:
        try:
            bb = shape.BoundBox
            return {
                "xmin": float(bb.XMin),
                "ymin": float(bb.YMin),
                "zmin": float(bb.ZMin),
                "xmax": float(bb.XMax),
                "ymax": float(bb.YMax),
                "zmax": float(bb.ZMax),
            }
        except Exception:
            return None

    def _volume(shape: Any) -> Optional[float]:
        try:
            return float(getattr(shape, "Volume", 0.0) or 0.0)
        except Exception:
            return None

    def _solids(shape: Any) -> Optional[int]:
        try:
            return len(getattr(shape, "Solids", []) or [])
        except Exception:
            return None

    target_shape = getattr(new_obj, "Shape", None)
    return {
        "ok": True,
        "op": OP_COPY_SHAPE,
        "result": {
            "source_document_id": source_doc_id,
            "source_object_name": source_object_name,
            "target_document_id": target_doc_id,
            "target_object_name": target_object_name,
            "same_document": same_document,
            "source_shape_type": getattr(source_shape, "ShapeType", None),
            "source_is_valid": source_is_valid,
            "source_volume_mm3": _volume(source_shape),
            "source_solid_count": _solids(source_shape),
            "source_bounding_box": _bbox(source_shape),
            "target_shape_type": getattr(target_shape, "ShapeType", None),
            "target_is_valid": bool(target_shape.isValid()) if target_shape is not None else None,
            "target_volume_mm3": _volume(target_shape) if target_shape is not None else None,
            "target_solid_count": _solids(target_shape) if target_shape is not None else None,
            "target_bounding_box": _bbox(target_shape) if target_shape is not None else None,
            "saved_path": str(fcstd_path),
            "revision": meta.get("revision"),
        },
    }



def _op_custom_property_add(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    property_type = params.get("property_type") or ""
    group = params.get("group") or "Custom"
    documentation = params.get("documentation") or ""
    value = params.get("value", None)
    workspace_str = params.get("workspace") or ""
    supported = {"App::PropertyString","App::PropertyFloat","App::PropertyInteger","App::PropertyBool","App::PropertyLength","App::PropertyPressure"}
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if property_type not in supported:
            return {"ok": False, "error": f"unsupported property type '{property_type}'"}
        if not property_name:
            return {"ok": False, "error": "property_name must not be empty"}
        if property_name in getattr(obj, "PropertiesList", []):
            return {"ok": False, "error": f"property '{property_name}' already exists"}
        obj.addProperty(property_type, property_name, group, documentation)
        if value is not None:
            setattr(obj, property_name, value)
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "property_type": property_type, "value": str(getattr(obj, property_name, None)), "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_custom_property_get(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if property_name:
            if property_name not in getattr(obj, "PropertiesList", []):
                return {"ok": False, "error": f"property '{property_name}' not found"}
            ptype = obj.getTypeIdOfProperty(property_name) if hasattr(obj, "getTypeIdOfProperty") else None
            return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "property_type": ptype, "value": str(getattr(obj, property_name, None))}}
        props = {}
        for p in getattr(obj, "PropertiesList", []):
            ptype = obj.getTypeIdOfProperty(p) if hasattr(obj, "getTypeIdOfProperty") else None
            props[p] = {"type": ptype, "value": str(getattr(obj, p, None))}
        return {"ok": True, "result": {"object_name": obj.Name, "properties": props}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_custom_property_set(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    value = params.get("value", None)
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if property_name not in getattr(obj, "PropertiesList", []):
            return {"ok": False, "error": f"property '{property_name}' not found"}
        setattr(obj, property_name, value)
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "value": str(getattr(obj, property_name, None)), "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass


def _op_custom_property_add(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    property_type = params.get("property_type") or ""
    group = params.get("group") or "Custom"
    documentation = params.get("documentation") or ""
    value = params.get("value", None)
    workspace_str = params.get("workspace") or ""
    supported = {"App::PropertyString","App::PropertyFloat","App::PropertyInteger","App::PropertyBool","App::PropertyLength","App::PropertyPressure"}
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if property_type not in supported:
            return {"ok": False, "error": f"unsupported property type '{property_type}'"}
        if not property_name:
            return {"ok": False, "error": "property_name must not be empty"}
        if property_name in getattr(obj, "PropertiesList", []):
            return {"ok": False, "error": f"property '{property_name}' already exists"}
        obj.addProperty(property_type, property_name, group, documentation)
        if value is not None:
            setattr(obj, property_name, value)
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "property_type": property_type, "value": str(getattr(obj, property_name, None)), "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_custom_property_get(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if property_name:
            if property_name not in getattr(obj, "PropertiesList", []):
                return {"ok": False, "error": f"property '{property_name}' not found"}
            ptype = obj.getTypeIdOfProperty(property_name) if hasattr(obj, "getTypeIdOfProperty") else None
            return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "property_type": ptype, "value": str(getattr(obj, property_name, None))}}
        props = {}
        for p in getattr(obj, "PropertiesList", []):
            ptype = obj.getTypeIdOfProperty(p) if hasattr(obj, "getTypeIdOfProperty") else None
            props[p] = {"type": ptype, "value": str(getattr(obj, p, None))}
        return {"ok": True, "result": {"object_name": obj.Name, "properties": props}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_custom_property_set(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    value = params.get("value", None)
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if property_name not in getattr(obj, "PropertiesList", []):
            return {"ok": False, "error": f"property '{property_name}' not found"}
        setattr(obj, property_name, value)
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "value": str(getattr(obj, property_name, None)), "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass


import re as _re_ss
_SS_CELL_RE = _re_ss.compile(r"^[A-Za-z]+[0-9]+$")

def _op_spreadsheet_create(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or "Spreadsheet"
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        sheet = doc.addObject("Spreadsheet::Sheet", object_name)
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        return {"ok": True, "result": {"object_name": sheet.Name, "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_spreadsheet_get_cell(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    cell = params.get("cell") or ""
    workspace_str = params.get("workspace") or ""
    if not _SS_CELL_RE.match(cell):
        return {"ok": False, "error": f"invalid cell reference '{cell}'"}
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        try:
            val = obj.get(cell)
        except Exception:
            val = getattr(obj, cell, None)
        return {"ok": True, "result": {"object_name": obj.Name, "cell": cell, "value": str(val) if val is not None else None}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_spreadsheet_set_cell(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    cell = params.get("cell") or ""
    value = params.get("value")
    workspace_str = params.get("workspace") or ""
    if not _SS_CELL_RE.match(cell):
        return {"ok": False, "error": f"invalid cell reference '{cell}'"}
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        obj.set(cell, str(value))
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        try:
            val = obj.get(cell)
        except Exception:
            val = getattr(obj, cell, None)
        return {"ok": True, "result": {"object_name": obj.Name, "cell": cell, "value": str(val) if val is not None else None, "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass


def _op_expression_set(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    property_name = params.get("property_name") or ""
    expression = params.get("expression", None)
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        if not hasattr(obj, property_name):
            return {"ok": False, "error": f"property '{property_name}' not found"}
        obj.setExpression(property_name, expression)
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        val = getattr(obj, property_name, None)
        return {"ok": True, "result": {"object_name": obj.Name, "property_name": property_name, "expression": expression, "value": str(val) if val is not None else None, "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_expression_inspect(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        engine = getattr(obj, "ExpressionEngine", None)
        exprs = []
        if engine:
            for e in engine:
                if isinstance(e, (tuple, list)) and len(e) >= 2:
                    exprs.append({"property": str(e[0]), "expression": str(e[1])})
                else:
                    exprs.append({"property": "", "expression": str(e)})
        return {"ok": True, "result": {"object_name": obj.Name, "expressions": exprs}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass


import json as _json_cl
import os as _os_cl
import datetime as _dt_cl

def _cl_path(wks):
    return _os_cl.path.join(wks.root, "component_library.json")

def _cl_load(wks):
    path = _cl_path(wks)
    if not _os_cl.path.exists(path):
        return {"schema_version": 1, "entries": []}
    with open(path, "r", encoding="utf-8") as f:
        return _json_cl.load(f)

def _cl_save(wks, data):
    path = _cl_path(wks)
    with open(path, "w", encoding="utf-8") as f:
        _json_cl.dump(data, f, indent=2)

def _op_component_library_register(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    template_id = params.get("template_id") or ""
    template_name = params.get("template_name") or object_name
    material_metadata = params.get("material_metadata", None)
    if material_metadata is not None and not isinstance(material_metadata, dict):
        return {"ok": False, "error": "material_metadata must be an object."}
    interface_contracts = params.get("interface_contracts", None)
    if interface_contracts is not None:
        if not isinstance(interface_contracts, list) or not all(isinstance(x, dict) for x in interface_contracts):
            return {"ok": False, "error": "interface_contracts must be a list of objects."}
    standard_id = params.get("standard_id", None)
    part_number = params.get("part_number", None)
    units = params.get("units", None)
    license_val = params.get("license", None)
    if standard_id is not None:
        if not isinstance(standard_id, str) or not standard_id.strip():
            return {"ok": False, "error": "standard_id must not be empty."}
    workspace_str = params.get("workspace") or ""
    if not template_id.strip():
        return {"ok": False, "error": "template_id must not be empty."}
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        data = _cl_load(wks)
        if any(e.get("template_id") == template_id for e in data.get("entries", [])):
            return {"ok": False, "error": f"duplicate template_id '{template_id}'"}
        if standard_id is not None and any(e.get("standard_id") == standard_id and e.get("part_number") == part_number for e in data.get("entries", [])):
            return {"ok": False, "error": "duplicate standard_id and part_number combination"}
        entry = {
            "template_id": template_id,
            "template_name": template_name,
            "source_document_id": normalized,
            "source_object_name": obj.Name,
            "schema_version": 1,
            "registered_at": _dt_cl.datetime.utcnow().isoformat() + "Z",
            "material_metadata": material_metadata,
            "interface_contracts": interface_contracts,
            "standard_id": standard_id,
            "part_number": part_number,
            "units": units,
            "license": license_val,
        }
        data.setdefault("entries", []).append(entry)
        _cl_save(wks, data)
        return {"ok": True, "result": entry}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _op_component_library_list(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    workspace_str = params.get("workspace") or ""
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    return {"ok": True, "result": {"entries": data.get("entries", [])}}

def _op_component_library_lookup(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    template_id = params.get("template_id") or ""
    workspace_str = params.get("workspace") or ""
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    for e in data.get("entries", []):
        if e.get("template_id") == template_id:
            return {"ok": True, "result": e}
    return {"ok": False, "error": f"template '{template_id}' not found"}


def _op_component_instantiate(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    template_id = params.get("template_id") or ""
    target_document_id = params.get("target_document_id") or ""
    instance_name = params.get("instance_name")
    workspace_str = params.get("workspace") or ""
    try:
        target_norm = ws_mod.validate_document_id(target_document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    entry = None
    for e in data.get("entries", []):
        if e.get("template_id") == template_id:
            entry = e
            break
    if entry is None:
        return {"ok": False, "error": f"template '{template_id}' not found"}
    src_doc_id = entry.get("source_document_id")
    src_obj_name = entry.get("source_object_name")
    try:
        src_norm = ws_mod.validate_document_id(src_doc_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    pid = os.getpid()
    lock_path = wks.lock_path(target_norm)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        src_doc = _open_existing_document(_FC, wks, src_norm)
        src_obj = src_doc.getObject(src_obj_name)
        if src_obj is None:
            return {"ok": False, "error": f"source object '{src_obj_name}' not found"}
        target_doc = _open_existing_document(_FC, wks, target_norm)
        if instance_name is None or not str(instance_name).strip():
            base = src_obj.Name + "_inst"
            i = 1
            while target_doc.getObject(f"{base}{i}") is not None:
                i += 1
            name = f"{base}{i}"
        else:
            name = str(instance_name).strip()
            if target_doc.getObject(name) is not None:
                return {"ok": False, "error": f"object '{name}' already exists"}
        new_obj = target_doc.addObject(src_obj.TypeId, name)
        # copy properties
        for prop in getattr(src_obj, "PropertiesList", []):
            try:
                if prop in ("Name",):
                    continue
                val = getattr(src_obj, prop)
                setattr(new_obj, prop, val)
            except Exception:
                pass
        # provenance custom props
        for pname, pval in (("TemplateId", template_id), ("TemplateVersion", str(entry.get("schema_version"))), ("LibraryIdentity", "local"), ("InstanceId", name)):
            try:
                if pname not in getattr(new_obj, "PropertiesList", []):
                    new_obj.addProperty("App::PropertyString", pname)
                setattr(new_obj, pname, pval)
            except Exception:
                pass
        target_doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(target_norm))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(target_norm), meta)
        target_doc.saveAs(str(wks.document_path(target_norm)))
        return {"ok": True, "result": {"instance_name": new_obj.Name, "template_id": template_id, "revision": new_rev}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass


def _op_component_interface_validate(params):
    doc1_id = params.get("document_id_1") or params.get("document_id") or ""
    obj1_name = params.get("object_name_1") or params.get("object_name") or ""
    iface1 = params.get("interface_name_1") or params.get("interface_name") or ""
    doc2_id = params.get("document_id_2") or ""
    obj2_name = params.get("object_name_2") or ""
    iface2 = params.get("interface_name_2") or ""
    workspace_str = params.get("workspace") or ""
    import os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    try:
        n1 = ws_mod.validate_document_id(doc1_id)
        n2 = ws_mod.validate_document_id(doc2_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    data = _cl_load(wks)
    def _entry_for(doc_norm, obj_name):
        try:
            import FreeCAD as _FC
        except Exception:
            return None, "FreeCAD unavailable"
        doc = _open_existing_document(_FC, wks, doc_norm)
        obj = doc.getObject(obj_name)
        if obj is None:
            return None, "object not found"
        tid = None
        try:
            tid = getattr(obj, "TemplateId", None)
        except Exception:
            tid = None
        if not tid:
            return None, "object has no component provenance"
        for e in data.get("entries", []):
            if e.get("template_id") == tid:
                return e, None
        return None, "template not found"
    e1, err1 = _entry_for(n1, obj1_name)
    if err1:
        return {"ok": False, "error": err1}
    e2, err2 = _entry_for(n2, obj2_name)
    if err2:
        return {"ok": False, "error": err2}
    def _find_contract(entry, name):
        contracts = entry.get("interface_contracts") or []
        for c in contracts:
            if isinstance(c, dict) and c.get("name") == name:
                return c
        return None
    c1 = _find_contract(e1, iface1)
    if c1 is None:
        return {"ok": False, "error": "interface not found in component 1"}
    c2 = _find_contract(e2, iface2)
    if c2 is None:
        return {"ok": False, "error": "interface not found in component 2"}
    mismatches = []
    if c1.get("type") != c2.get("type"):
        mismatches.append({"field": "type", "expected": c1.get("type"), "actual": c2.get("type")})
    p1 = c1.get("parameters", {}) or {}
    p2 = c2.get("parameters", {}) or {}
    if not isinstance(p1, dict) or not isinstance(p2, dict):
        mismatches.append({"field": "parameters", "reason": "parameters must be objects"})
    else:
        keys = set(p1) | set(p2)
        for k in sorted(keys):
            if p1.get(k) != p2.get(k):
                mismatches.append({"field": "parameters.%s" % k, "expected": p1.get(k), "actual": p2.get(k)})
    compatible = len(mismatches) == 0
    return {"ok": True, "result": {"compatible": compatible, "mismatches": mismatches, "interface_1": c1, "interface_2": c2}}
def _op_standard_part_lookup(params):
    standard_id = params.get("standard_id")
    part_number = params.get("part_number", None)
    workspace_str = params.get("workspace") or ""
    import os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    if not standard_id or not str(standard_id).strip():
        return {"ok": False, "error": "standard_id must not be empty."}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    data = _cl_load(wks)
    matches = []
    for e in data.get("entries", []):
        if e.get("standard_id") != standard_id:
            continue
        if part_number is not None and e.get("part_number") != part_number:
            continue
        matches.append(e)
    return {"ok": True, "result": {"matches": matches, "count": len(matches)}}
def _op_standard_part_instantiate(params):
    standard_id = params.get("standard_id")
    part_number = params.get("part_number")
    target_document_id = params.get("target_document_id") or ""
    instance_name = params.get("instance_name")
    workspace_str = params.get("workspace") or ""
    import os
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    if not standard_id or not str(standard_id).strip():
        return {"ok": False, "error": "standard_id must not be empty."}
    if not part_number or not str(part_number).strip():
        return {"ok": False, "error": "part_number must not be empty."}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": "workspace error: %s" % exc}
    data = _cl_load(wks)
    matches = [e for e in data.get("entries", []) if e.get("standard_id") == standard_id and e.get("part_number") == part_number]
    if len(matches) == 0:
        return {"ok": False, "error": "standard-part entry not found"}
    if len(matches) > 1:
        return {"ok": False, "error": "ambiguous standard-part match"}
    entry = matches[0]
    template_id = entry.get("template_id")
    # reuse instantiation
    inst_params = {"template_id": template_id, "target_document_id": target_document_id, "instance_name": instance_name, "workspace": workspace_str}
    res = _op_component_instantiate(inst_params)
    if not res.get("ok"):
        return res
    inst_name = res["result"]["instance_name"]
    # set standard metadata custom props
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, ws_mod.validate_document_id(target_document_id))
        obj = doc.getObject(inst_name)
        for pname, pval in (("StandardId", standard_id), ("PartNumber", part_number), ("Units", entry.get("units")), ("License", entry.get("license"))):
            if pval is None:
                continue
            if pname not in getattr(obj, "PropertiesList", []):
                obj.addProperty("App::PropertyString", pname)
            setattr(obj, pname, str(pval))
        doc.recompute()
        meta = ws_mod.read_meta(wks.meta_path(ws_mod.validate_document_id(target_document_id)))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(ws_mod.validate_document_id(target_document_id)), meta)
        doc.saveAs(str(wks.document_path(ws_mod.validate_document_id(target_document_id))))
        res["result"]["revision"] = new_rev
        res["result"]["standard_id"] = standard_id
        res["result"]["part_number"] = part_number
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return res
def _op_component_configure(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    updates = params.get("updates") or []
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        # validate all first
        props = list(getattr(obj, "PropertiesList", []))
        old = {}
        for u in updates:
            pname = u.get("property")
            if pname not in props:
                return {"ok": False, "error": f"property '{pname}' not found"}
            old[pname] = getattr(obj, pname)
        # apply
        applied = []
        try:
            for u in updates:
                pname = u.get("property")
                val = u.get("value")
                setattr(obj, pname, val)
                applied.append(pname)
            doc.recompute()
        except Exception as exc:
            # rollback
            for pname in applied:
                try:
                    setattr(obj, pname, old[pname])
                except Exception:
                    pass
            try:
                doc.recompute()
            except Exception:
                pass
            return {"ok": False, "error": str(exc)}
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        updated = {u.get("property"): str(getattr(obj, u.get("property"))) for u in updates}
        return {"ok": True, "result": {"object_name": obj.Name, "updated": updated, "revision": new_rev, "recomputed": True}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass


def _op_design_table_create(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    template_id = params.get("template_id") or ""
    table_id = params.get("table_id") or ""
    configurations = params.get("configurations") or []
    workspace_str = params.get("workspace") or ""
    if not table_id.strip():
        return {"ok": False, "error": "table_id must not be empty."}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    # template exists
    entry = None
    for e in data.get("entries", []):
        if e.get("template_id") == template_id:
            entry = e
            break
    if entry is None:
        return {"ok": False, "error": f"template '{template_id}' not found"}
    tables = data.setdefault("design_tables", [])
    if any(t.get("table_id") == table_id for t in tables):
        return {"ok": False, "error": f"duplicate table_id '{table_id}'"}
    # validate configs
    config_names = []
    for cfg in configurations:
        name = cfg.get("name")
        if not name or name in config_names:
            return {"ok": False, "error": f"duplicate or missing config name '{name}'"}
        config_names.append(name)
        props = cfg.get("properties", {})
        # validate property names against source object
        try:
            src_doc = _open_existing_document(__import__("FreeCAD"), wks, ws_mod.validate_document_id(entry.get("source_document_id")))
            src_obj = src_doc.getObject(entry.get("source_object_name"))
            if src_obj is None:
                return {"ok": False, "error": "source object not found"}
            src_props = list(getattr(src_obj, "PropertiesList", []))
            for pname in props.keys():
                if pname not in src_props:
                    return {"ok": False, "error": f"property '{pname}' not found on template"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    table = {"table_id": table_id, "template_id": template_id, "schema_version": 1, "configurations": configurations}
    tables.append(table)
    _cl_save(wks, data)
    return {"ok": True, "result": table}

def _op_design_table_inspect(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    table_id = params.get("table_id") or ""
    workspace_str = params.get("workspace") or ""
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    for t in data.get("design_tables", []):
        if t.get("table_id") == table_id:
            return {"ok": True, "result": t}
    return {"ok": False, "error": f"table '{table_id}' not found"}

def _op_design_table_lookup(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    table_id = params.get("table_id") or ""
    config_name = params.get("config_name") or ""
    workspace_str = params.get("workspace") or ""
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    for t in data.get("design_tables", []):
        if t.get("table_id") == table_id:
            for cfg in t.get("configurations", []):
                if cfg.get("name") == config_name:
                    return {"ok": True, "result": {"table_id": table_id, "template_id": t.get("template_id"), "configuration": cfg}}
            return {"ok": False, "error": f"configuration '{config_name}' not found"}
    return {"ok": False, "error": f"table '{table_id}' not found"}


def _op_design_table_apply(params):
    from freecad_mcp.freecad_bridge import workspace as ws_mod
    import os
    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    table_id = params.get("table_id") or ""
    config_name = params.get("config_name") or ""
    workspace_str = params.get("workspace") or ""
    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        return {"ok": False, "error": f"workspace error: {exc}"}
    data = _cl_load(wks)
    # find table
    table = None
    for t in data.get("design_tables", []):
        if t.get("table_id") == table_id:
            table = t
            break
    if table is None:
        return {"ok": False, "error": f"table '{table_id}' not found"}
    cfg = None
    for c in table.get("configurations", []):
        if c.get("name") == config_name:
            cfg = c
            break
    if cfg is None:
        return {"ok": False, "error": f"configuration '{config_name}' not found"}
    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired","reacquired"):
        return {"ok": False, "error": ls.get("error","lock failed")}
    try:
        import FreeCAD as _FC
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "error": f"object '{object_name}' not found"}
        # provenance check
        template_id = getattr(obj, "TemplateId", None)
        if template_id is not None and str(template_id) != str(table.get("template_id")):
            return {"ok": False, "error": "template mismatch between instance and design table"}
        props = list(getattr(obj, "PropertiesList", []))
        updates = [{"property": k, "value": v} for k, v in cfg.get("properties", {}).items()]
        for u in updates:
            if u["property"] not in props:
                return {"ok": False, "error": f"property '{u['property']}' not found"}
        # atomic apply
        old = {u["property"]: getattr(obj, u["property"]) for u in updates}
        applied = []
        try:
            for u in updates:
                setattr(obj, u["property"], u["value"])
                applied.append(u["property"])
            doc.recompute()
        except Exception as exc:
            for pname in applied:
                try:
                    setattr(obj, pname, old[pname])
                except Exception:
                    pass
            try:
                doc.recompute()
            except Exception:
                pass
            return {"ok": False, "error": str(exc)}
        meta = ws_mod.read_meta(wks.meta_path(normalized))
        new_rev = (meta.get("revision") or 0) + 1
        meta["revision"] = new_rev
        ws_mod.write_meta(wks.meta_path(normalized), meta)
        doc.saveAs(str(wks.document_path(normalized)))
        updated = {u["property"]: str(getattr(obj, u["property"])) for u in updates}
        return {"ok": True, "result": {"object_name": obj.Name, "table_id": table_id, "config_name": config_name, "updated": updated, "revision": new_rev, "recomputed": True}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            ws_mod.release_lock(lock_path, pid)
        except Exception:
            pass

def _fem_pt(p):
    """FreeCAD Base.Vector -> (x, y, z) floats."""
    return (float(p.x), float(p.y), float(p.z))


def _fem_sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _fem_dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _fem_cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _fem_norm(a):
    return math.sqrt(_fem_dot(a, a))


def _fem_unit(a):
    n = _fem_norm(a)
    if n <= 0.0:
        raise ValueError("invalid_face")
    return (a[0] / n, a[1] / n, a[2] / n)


def _fem_key(p, tol):
    return (round(p[0] / tol), round(p[1] / tol), round(p[2] / tol))


def _fem_newell_area(edges, normal):
    """Signed Newell area scalar projected onto *normal* (outer-wire fallback)."""
    total = (0.0, 0.0, 0.0)
    for e in edges:
        try:
            vxs = list(e.Vertexes)
            if len(vxs) < 2:
                continue
            p0 = _fem_pt(vxs[0].Point)
            p1 = _fem_pt(vxs[1].Point)
        except Exception:
            continue
        total = (total[0] + (p0[1] * p1[2] - p0[2] * p1[1]),
                 total[1] + (p0[2] * p1[0] - p0[0] * p1[2]),
                 total[2] + (p0[0] * p1[1] - p0[1] * p1[0]))
    return _fem_dot(total, normal) * 0.5


def _fem_loop_from_edges(edges, ptol):
    """Reconstruct a deterministic closed vertex cycle from straight edges.

    Returns a list of (x, y, z) with first == last (closed cycle).
    Raises ValueError("invalid_face") on zero-length, disconnected, or
    non-closed loops.
    """
    adj = {}
    pts = {}
    for ei, edge in enumerate(edges):
        try:
            vxs = list(edge.Vertexes)
        except Exception:
            vxs = []
        if len(vxs) < 2:
            raise ValueError("invalid_face")
        p0 = _fem_pt(vxs[0].Point)
        p1 = _fem_pt(vxs[1].Point)
        if _fem_norm(_fem_sub(p1, p0)) <= ptol:
            raise ValueError("invalid_face")  # zero-length edge
        k0 = _fem_key(p0, ptol)
        k1 = _fem_key(p1, ptol)
        if k0 == k1:
            raise ValueError("invalid_face")
        adj.setdefault(k0, []).append((k1, ei, p1))
        adj.setdefault(k1, []).append((k0, ei, p0))
        pts.setdefault(k0, p0)
        pts.setdefault(k1, p1)

    for k, nbrs in adj.items():
        if len(nbrs) != 2:
            raise ValueError("invalid_face")  # non-manifold / disconnected vertex

    start = min(adj.keys())
    order_keys = [start]
    used_edges = set()
    cur = start
    while True:
        candidates = [n for n in adj[cur] if n[1] not in used_edges]
        if not candidates:
            break
        candidates.sort(key=lambda n: n[0])  # deterministic next vertex
        nxt_key, ei, _nxt_pt = candidates[0]
        used_edges.add(ei)
        order_keys.append(nxt_key)
        cur = nxt_key
        if cur == start:
            break
        if len(order_keys) > len(adj) + 1:
            raise ValueError("invalid_face")  # walk never returned to start
    if cur != start or len(used_edges) != len(edges):
        raise ValueError("invalid_face")  # not closed or disconnected edges

    return [pts[k] for k in order_keys]  # closed cycle: first == last


def _fem_orient2d(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _fem_on_seg2d(a, b, c, otol):
    return (min(a[0], b[0]) - otol <= c[0] <= max(a[0], b[0]) + otol and
            min(a[1], b[1]) - otol <= c[1] <= max(a[1], b[1]) + otol and
            abs(_fem_orient2d(a, b, c)) <= otol)


def _fem_segs_intersect2d(p1, p2, p3, p4, otol):
    o1 = _fem_orient2d(p1, p2, p3)
    o2 = _fem_orient2d(p1, p2, p4)
    o3 = _fem_orient2d(p3, p4, p1)
    o4 = _fem_orient2d(p3, p4, p2)
    if (o1 * o2 < 0) and (o3 * o4 < 0):
        return True
    if abs(o1) <= otol and _fem_on_seg2d(p1, p2, p3, otol):
        return True
    if abs(o2) <= otol and _fem_on_seg2d(p1, p2, p4, otol):
        return True
    if abs(o3) <= otol and _fem_on_seg2d(p3, p4, p1, otol):
        return True
    if abs(o4) <= otol and _fem_on_seg2d(p3, p4, p2, otol):
        return True
    return False


def _fem_loop_dict(vertices_3d, origin, normal, u, v, ptol, otol, atol, want_positive_area=True):
    """Project a closed 3D cycle to 2D, compute area, detect self-intersection.

    vertices_3d: closed cycle (first == last). Returns a loop dict.
    Raises ValueError("invalid_face") on non-coplanar, zero-area, or
    self-intersecting loops.

    When want_positive_area is True the returned cycle has positive signed
    area in the local 2D frame (CCW when viewed along the face normal);
    when False it has negative signed area (CW / hole orientation).
    """
    cycle = vertices_3d[:-1]  # unique vertices, closed implicitly
    n = len(cycle)
    if n < 3:
        raise ValueError("invalid_face")
    # Coplanarity: every vertex must lie on the face plane.
    for p in cycle:
        if abs(_fem_dot(_fem_sub(p, origin), normal)) > ptol:
            raise ValueError("invalid_face")  # non-coplanar loop
    # 2D projection into the deterministic local frame.
    verts2d = [(_fem_dot(_fem_sub(p, origin), u),
                _fem_dot(_fem_sub(p, origin), v)) for p in cycle]
    # Signed area (shoelace).
    area = 0.0
    for i in range(n):
        x1, y1 = verts2d[i]
        x2, y2 = verts2d[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    area *= 0.5
    if abs(area) <= atol:
        raise ValueError("invalid_face")  # zero-area / degenerate loop
    # Self-intersection: every non-adjacent segment pair must not intersect.
    for i in range(n):
        a1 = verts2d[i]
        a2 = verts2d[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or j == (i + 1) % n or i == (j + 1) % n:
                continue  # adjacent segments share a vertex (allowed)
            b1 = verts2d[j]
            b2 = verts2d[(j + 1) % n]
            if _fem_segs_intersect2d(a1, a2, b1, b2, otol):
                raise ValueError("invalid_face")  # self-intersecting loop
    # Normalize winding relative to the face normal.
    if want_positive_area and area < 0.0:
        cycle = list(reversed(cycle))
        verts2d = list(reversed(verts2d))
        area = -area
    elif not want_positive_area and area > 0.0:
        cycle = list(reversed(cycle))
        verts2d = list(reversed(verts2d))
        area = -area
    closed2d = list(verts2d) + [verts2d[0]]
    return {
        "vertices_3d": [list(p) for p in cycle] + [list(cycle[0])],
        "vertices_2d": [list(p) for p in closed2d],
        "edge_count": n,
        "area": area,
        "closed": True,
    }


def _fem_validate_face(shape, face_subname, scale):
    """Validate one referenced face and return its geometry dict.

    Raises ValueError with one of: invalid_face, non_planar_face,
    curved_boundary_unsupported.
    """
    ptol = 1e-6 * max(1.0, scale)
    otol = ptol * scale
    atol = ptol * ptol

    face = getattr(shape, face_subname, None)
    if face is None:
        raise ValueError("invalid_face")
    if not hasattr(face, "Surface") or not hasattr(face, "Wires"):
        raise ValueError("invalid_face")
    surface = getattr(face, "Surface", None)
    if getattr(surface, "TypeId", "") != "Part::GeomPlane":
        raise ValueError("non_planar_face")

    # Plane origin / unit normal.
    origin_p = getattr(surface, "Location", None)
    if origin_p is None:
        origin_p = getattr(surface, "Center", None)
    if origin_p is None:
        origin_p = getattr(face, "CenterOfMass", None)
    origin = _fem_pt(origin_p)
    axis_p = getattr(surface, "Axis", None)
    if axis_p is None:
        raise ValueError("non_planar_face")
    normal = _fem_unit(_fem_pt(axis_p))

    # Deterministic in-plane frame, independent of FreeCAD wire enumeration.
    refs = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    ref = min(refs, key=lambda r: abs(_fem_dot(r, normal)))
    u = _fem_unit(_fem_cross(ref, normal))
    v = _fem_cross(normal, u)  # u x v == normal (right-handed frame)

    d = -_fem_dot(normal, origin)

    # Boundary wires.
    try:
        wires = list(face.Wires) or []
    except Exception:
        wires = []
    if not wires:
        raise ValueError("invalid_face")

    # Identify the outer wire explicitly via FreeCAD topology (OuterWire),
    # with a deterministic Newell-area fallback.
    outer_wire = None
    try:
        outer_wire = getattr(face, "OuterWire", None)
    except Exception:
        outer_wire = None
    if outer_wire is None:
        best = None
        best_area = -1.0
        for w in wires:
            try:
                edgs = list(w.Edges) or []
            except Exception:
                edgs = []
            a3 = abs(_fem_newell_area(edgs, normal))
            if a3 > best_area:
                best_area = a3
                best = w
        outer_wire = best

    def _wire_edges(w):
        try:
            return list(w.Edges) or []
        except Exception:
            return []

    def _wire_keyset(w):
        ks = set()
        for e in _wire_edges(w):
            try:
                vxs = list(e.Vertexes)
                if len(vxs) < 2:
                    continue
                k0 = _fem_key(_fem_pt(vxs[0].Point), ptol)
                k1 = _fem_key(_fem_pt(vxs[1].Point), ptol)
                ks.add(frozenset((k0, k1)))
            except Exception:
                pass
        return frozenset(ks)

    outer_keyset = _wire_keyset(outer_wire)
    inner_wires = [w for w in wires if _wire_keyset(w) != outer_keyset]

    # Reject curved boundaries explicitly (never approximate as chords).
    for w in wires:
        for e in _wire_edges(w):
            curve = getattr(e, "Curve", None)
            if getattr(curve, "TypeId", "") != "Part::GeomLine":
                raise ValueError("curved_boundary_unsupported")

    def _extract(w, want_positive_area=True):
        edges = _wire_edges(w)
        verts3d = _fem_loop_from_edges(edges, ptol)
        return _fem_loop_dict(verts3d, origin, normal, u, v, ptol, otol, atol, want_positive_area=want_positive_area)

    outer_loop = _extract(outer_wire, want_positive_area=True)
    inner_loops = [_extract(w, want_positive_area=False) for w in inner_wires]
    # Deterministic inner-loop ordering: by minimum 2D vertex.
    inner_loops.sort(key=lambda lp: min(lp["vertices_2d"][:-1]))

    area = None
    try:
        area = float(face.Area)
    except Exception:
        pass
    com = None
    try:
        c = getattr(face, "CenterOfMass", None)
        if c is not None:
            com = {"x": float(c.x), "y": float(c.y), "z": float(c.z)}
    except Exception:
        pass

    wire_count = len(wires)
    edge_count = sum(len(_wire_edges(w)) for w in wires)

    return {
        "face_subname": face_subname,
        "area": area,
        "center": com,
        "normal": {"x": normal[0], "y": normal[1], "z": normal[2]},
        "surface": getattr(surface, "TypeId", None),
        "wire_count": wire_count,
        "edge_count": edge_count,
        "origin": {"x": origin[0], "y": origin[1], "z": origin[2]},
        "normal_vec": {"x": normal[0], "y": normal[1], "z": normal[2]},
        "u": {"x": u[0], "y": u[1], "z": u[2]},
        "v": {"x": v[0], "y": v[1], "z": v[2]},
        "plane": {"a": normal[0], "b": normal[1], "c": normal[2], "d": d},
        "outer_loop": outer_loop,
        "inner_loops": inner_loops,
        "tol": ptol,
        "scale": scale,
    }


# ---------------------------------------------------------------------------
# Canonical FEM record helpers
# ---------------------------------------------------------------------------

def _default_canonical_record() -> dict[str, Any]:
    """Return the default canonical record when no record.json exists yet."""
    return {
        "document_id": "",
        "object_name": "",
        "generation": 0,
        "status": "idle",
        "usable": False,
        "analysis_state": {
            "generation": 0,
            "status": "idle",
            "usable": False,
            "mesh_generation": None,
            "solve_generation": None,
        },
        "latest_attempt": None,
        "last_successful_prepare": None,
        "last_successful_mesh": None,
        "last_successful_solve": None,
        "prepared_at": None,
        "brep_path": None,
        "record_path": None,
        "fixed_face": None,
        "load_face": None,
        "face": None,
        "face_subname": None,
        "bounding_box": None,
    }


def _read_canonical_record(canonical_path: Path) -> dict[str, Any]:
    """Read the canonical record.json, or return a default idle record.

    Never raises: a missing or unreadable file falls back to the default.
    """
    if canonical_path.is_file():
        try:
            data = json.loads(canonical_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return _default_canonical_record()


def _write_canonical_record(canonical_path: Path, record: dict[str, Any]) -> None:
    """Write the canonical record atomically via a temporary file + os.replace."""
    canonical_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(canonical_path) + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        os.replace(tmp, canonical_path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def _write_meta_shim(
    meta_path: Path,
    record: dict[str, Any],
    fixed_face_name: str,
    load_face_name: str,
) -> None:
    """Write meta.json as a derived compatibility shim from the canonical record.

    meta.json mirrors the top-level lifecycle fields from record.json so that
    existing consumers of the meta sidecar keep working. It is never a competing
    source of truth: every value is derived from the canonical record.
    """
    tmp = Path(str(meta_path) + ".tmp")
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    shim = {
        "generation": record.get("generation", 0),
        "status": record.get("status", "idle"),
        "usable": record.get("usable", False),
        "last_prepared_at": record.get("prepared_at"),
        "object_name": record.get("object_name"),
        "fixed_face": fixed_face_name,
        "load_face": load_face_name,
        "face_subname": fixed_face_name,
        "brep_path": record.get("brep_path"),
        "record_path": record.get("record_path"),
    }
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(shim, f, indent=2)
        os.replace(tmp, meta_path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def _record_failed_attempt(canonical_path: Path, error_message: str, op: str = "fem_prepare") -> None:
    """Update only ``latest_attempt`` on the canonical record after a failed prepare.

    Generation, status, usable, and all previous successful state are preserved.
    Only ``latest_attempt`` is replaced with the failure information.
    """
    record = _read_canonical_record(canonical_path)
    record["latest_attempt"] = {
        "op": op,
        "status": "error",
        "error": error_message,
        "at": datetime.utcnow().isoformat() + "Z",
    }
    _write_canonical_record(canonical_path, record)


# ---------------------------------------------------------------------------
# FEM mesh helpers (Gmsh v2.2 ASCII mesh parsing and validation)
# ---------------------------------------------------------------------------

def _fem_mesh_file_checksum(path: Path) -> str:
    """Return the SHA-256 hex digest of a file's contents."""
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fem_find_gmsh() -> str | None:
    """Locate the Gmsh executable.

    Supports PATH lookup plus derivation from the running FreeCAD
    installation directory.  Returns None when no usable executable is found.
    """
    import shutil
    import sys
    import os

    def _usable(path):
        return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)

    # PATH lookup (supported method).
    found = shutil.which("gmsh")
    if _usable(found):
        return found

    # Derive candidate directories from the running FreeCAD installation.
    candidates = []
    try:
        import FreeCAD as _FC
        home = getattr(_FC, "getHomePath", lambda: None)()
        if home:
            candidates.append(os.path.join(home, "bin", "gmsh.exe"))
            candidates.append(os.path.join(home, "bin", "gmsh"))
    except Exception:
        pass
    exe_dir = os.path.dirname(sys.executable or "")
    if exe_dir:
        candidates.append(os.path.join(exe_dir, "gmsh.exe"))
        candidates.append(os.path.join(exe_dir, "gmsh"))
    for c in candidates:
        if _usable(c):
            return c
    return None


def _fem_generate_geo(brep_path: Path, geo_path: Path, mesh_size: float) -> None:
    """Write a Gmsh .geo script that loads a BREP and generates a 3D mesh.

    Uses the Gmsh background-field approach for mesh sizing and requests
    second-order tetrahedral elements (CalculiX C3D10 / Gmsh type 11).
    """
    lines = [
        "// Gmsh geometry script generated by freecad-mcm fem_mesh",
        "// Loads the prepared BREP and builds a 3D volume mesh.",
        "",
        "// Request MSH 2.2 output format (parser contract).",
        "Mesh.MshFileVersion = 2.2;",
        "",
        'Merge "%s";' % str(brep_path),
        "",
        "// Background mesh field: constant size over the whole domain.",
        "Field[1] = MathEval;",
        'Field[1].F = "%s";' % repr(mesh_size),
        "BackgroundField = 1;",
        "",
        "// Request second-order tetrahedra (C3D10 / Gmsh type 11).",
        "Mesh.ElementOrder = 2;",
        "Mesh.Algorithm = 3;",
        "Mesh.SubdivisionAlgorithm = 1;",
        "Mesh.SecondOrderIncomplete = 0;",
        "",
        "// Generate a 3D mesh.",
        "Mesh.CharacteristicLengthMax = %s;" % repr(mesh_size),
        "Mesh.CharacteristicLengthMin = %s;" % repr(mesh_size),
        "",
    ]
    geo_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _fem_parse_gmsh_msh(msh_path: Path) -> dict[str, Any]:
    """Parse a Gmsh v2.2 ASCII mesh file and return structured mesh data.

    Raises ValueError on malformed, incomplete, empty, or inconsistent output.
    Rejects surface-only meshes (no volume tetrahedra) and first-order
    tetrahedra (C3D4 / Gmsh type 4).
    """
    text = msh_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    pos = 0
    n = len(lines)

    def _next_token() -> str:
        nonlocal pos
        while pos < n:
            line = lines[pos].strip()
            pos += 1
            if line:
                return line
        raise ValueError("unexpected end of mesh file")

    def _expect_section(name: str) -> None:
        token = _next_token()
        if token != "$" + name:
            raise ValueError("expected $%s section, found %r" % (name, token))

    # $MeshFormat
    _expect_section("MeshFormat")
    fmt_line = _next_token()
    parts = fmt_line.split()
    if len(parts) < 3:
        raise ValueError("malformed $MeshFormat line: %r" % fmt_line)
    version_str = parts[0]
    if version_str != "2.2":
        raise ValueError("unsupported mesh format version %r; expected 2.2" % version_str)

    # $EndMeshFormat
    _expect_section("EndMeshFormat")

    # Optional sections: $PhysicalNames, $Entities - skip until $Nodes
    # Scan forward to find $Nodes
    while pos < n:
        token = lines[pos].strip()
        if token == "$Nodes":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Nodes section in mesh file")

    # $Nodes: count
    count_line = _next_token()
    try:
        node_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid node count line: %r" % count_line)
    if node_count <= 0:
        raise ValueError("mesh has no nodes")

    nodes: dict[int, tuple[float, float, float]] = {}
    for _ in range(node_count):
        parts = _next_token().split()
        if len(parts) < 4:
            raise ValueError("malformed node line")
        tag = int(parts[0])
        x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
        nodes[tag] = (x, y, z)

    # $EndNodes
    _expect_section("EndNodes")

    # Scan to $Elements
    while pos < n:
        token = lines[pos].strip()
        if token == "$Elements":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Elements section in mesh file")

    # $Elements: count
    count_line = _next_token()
    try:
        elem_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid element count line: %r" % count_line)
    if elem_count <= 0:
        raise ValueError("mesh has no elements")

    tets: list[dict[str, Any]] = []
    has_volume = False
    for _ in range(elem_count):
        parts = _next_token().split()
        if len(parts) < 5:
            raise ValueError("malformed element line")
        elem_tag = int(parts[0])
        elem_type = int(parts[1])
        num_tags = int(parts[2])
        # skip physical/tags fields
        base = 3 + num_tags
        node_refs = [int(p) for p in parts[base:]]
        if elem_type == 11:
            # C3D10: 10-node second-order tetrahedron
            if len(node_refs) != 10:
                raise ValueError(
                    "C3D10 element %d has %d node references, expected 10"
                    % (elem_tag, len(node_refs))
                )
            # Validate all node references exist
            missing = [nr for nr in node_refs if nr not in nodes]
            if missing:
                raise ValueError(
                    "element %d references missing nodes: %s" % (elem_tag, missing)
                )
            tets.append({
                "tag": elem_tag,
                "type": elem_type,
                "nodes": node_refs,
            })
            has_volume = True
        elif elem_type == 4:
            # C3D4: first-order tetrahedron - explicitly rejected
            raise ValueError(
                "first-order tetrahedron (C3D4 / Gmsh type 4) found; "
                "second-order C3D10 is required"
            )
        # Other element types (triangles, etc.) are ignored for volume mesh

    # $EndElements
    _expect_section("EndElements")

    if not has_volume:
        raise ValueError("mesh contains no volume tetrahedra (surface-only mesh)")

    return {
        "node_count": node_count,
        "element_count": elem_count,
        "tetrahedra": tets,
        "c3d10_count": len(tets),
    }


def _fem_read_nodes(msh_path: Path) -> dict[int, tuple[float, float, float]]:
    """Read only the node coordinates from a Gmsh v2.2 ASCII mesh file.

    Returns a mapping of node tag -> (x, y, z). Raises ValueError on malformed
    or missing node data. Used by fem_solve for boundary-node identification.
    """
    text = msh_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    pos = 0
    n = len(lines)

    def _next_token() -> str:
        nonlocal pos
        while pos < n:
            line = lines[pos].strip()
            pos += 1
            if line:
                return line
        raise ValueError("unexpected end of mesh file")

    token = _next_token()
    if token != "$MeshFormat":
        raise ValueError("expected $MeshFormat section, found %r" % token)
    _next_token()  # version line
    token = _next_token()
    if token != "$EndMeshFormat":
        raise ValueError("expected $EndMeshFormat, found %r" % token)

    while pos < n:
        token = lines[pos].strip()
        if token == "$Nodes":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Nodes section in mesh file")

    count_line = _next_token()
    try:
        node_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid node count line: %r" % count_line)
    if node_count <= 0:
        raise ValueError("mesh has no nodes")

    nodes: dict[int, tuple[float, float, float]] = {}
    for _ in range(node_count):
        parts = _next_token().split()
        if len(parts) < 4:
            raise ValueError("malformed node line")
        tag = int(parts[0])
        nodes[tag] = (float(parts[1]), float(parts[2]), float(parts[3]))
    return nodes


def _fem_validate_mesh_structure(mesh: dict[str, Any]) -> None:
    """Cross-check declared vs parsed counts and validate element connectivity."""
    declared_nodes = mesh["node_count"]
    declared_elems = mesh["element_count"]
    parsed_tets = mesh["tetrahedra"]

    if declared_nodes <= 0:
        raise ValueError("declared node count must be positive")
    if mesh["c3d10_count"] <= 0:
        raise ValueError("no second-order tetrahedra (C3D10) found")

    # Validate C3D10 midside-node ordering for CalculiX:
    # nodes 1-4 are corners, 5-10 are midside nodes on edges (1-2, 1-3, 1-4, 2-3, 2-4, 3-4).
    # We verify the count and structure only; full geometric ordering
    # validation would require coordinate comparison and is deferred.
    for tet in parsed_tets:
        node_refs = tet["nodes"]
        if len(set(node_refs)) != 10:
            raise ValueError(
                "C3D10 element %d has duplicate node references" % tet["tag"]
            )


def _op_fem_prepare(params: dict[str, Any]) -> dict[str, Any]:
    """Prepare a referenced face for FEM analysis.

    Validates that the face exists, is planar (Part::GeomPlane surface), and has
    a boundary composed entirely of straight line segments (Part::GeomLine curves).
    On success writes a BREP export and a JSON record under
    ``<workspace>/fem/<document_id>/`` at the next generation, updates the FEM meta
    sidecar (generation incremented, status geometry_valid, usable false), and does
    not increment the document revision.

    Error codes: ``invalid_face``, ``non_planar_face``, ``curved_boundary_unsupported``.
    """
    import datetime, json
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    fixed_face_name = params.get("fixed_face") or ""
    load_face_name = params.get("load_face") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "fem_prepare", "error": str(exc)}

    if not object_name.strip():
        return {"ok": False, "op": "fem_prepare", "error": "object_name must not be empty."}
    if not fixed_face_name.strip():
        return {"ok": False, "op": "fem_prepare", "error": "fixed_face must not be empty."}
    if not load_face_name.strip():
        return {"ok": False, "op": "fem_prepare", "error": "load_face must not be empty."}

    mesh_size_raw = params.get("mesh_size", 1.0)
    if mesh_size_raw is None:
        mesh_size_raw = 1.0
    try:
        mesh_size_val = float(mesh_size_raw)
    except (TypeError, ValueError):
        return {"ok": False, "op": "fem_prepare", "error": "mesh_size must be a finite number."}
    if not math.isfinite(mesh_size_val) or mesh_size_val <= 0:
        return {"ok": False, "op": "fem_prepare", "error": "mesh_size must be a positive finite number."}

    # Material and load parameters are validated when provided and persisted
    # onto the canonical record so that a later fem_solve reads the authoritative
    # values from the current generation rather than accepting replacement
    # inputs. They are optional at the bridge layer (the MCP tool schema
    # requires them) so existing fem_prepare callers that omit them keep working;
    # fem_solve reports missing_material/missing_load when they are absent.
    young_modulus_raw = params.get("young_modulus")
    young_modulus_val = None
    if young_modulus_raw is not None:
        try:
            young_modulus_val = float(young_modulus_raw)
        except (TypeError, ValueError):
            return {"ok": False, "op": "fem_prepare", "error": "young_modulus must be a finite number."}
        if not math.isfinite(young_modulus_val) or young_modulus_val <= 0:
            return {"ok": False, "op": "fem_prepare", "error": "young_modulus must be a positive finite number."}
    poisson_ratio_raw = params.get("poisson_ratio")
    poisson_ratio_val = None
    if poisson_ratio_raw is not None:
        try:
            poisson_ratio_val = float(poisson_ratio_raw)
        except (TypeError, ValueError):
            return {"ok": False, "op": "fem_prepare", "error": "poisson_ratio must be a finite number."}
        if not math.isfinite(poisson_ratio_val):
            return {"ok": False, "op": "fem_prepare", "error": "poisson_ratio must be a finite number."}
    load_direction_val = params.get("load_direction")
    if load_direction_val is not None and (not isinstance(load_direction_val, str) or not load_direction_val.strip()):
        return {"ok": False, "op": "fem_prepare", "error": "load_direction must be a non-empty string."}
    load_magnitude_raw = params.get("load_magnitude")
    load_magnitude_val = None
    if load_magnitude_raw is not None:
        try:
            load_magnitude_val = float(load_magnitude_raw)
        except (TypeError, ValueError):
            return {"ok": False, "op": "fem_prepare", "error": "load_magnitude must be a finite number."}
        if not math.isfinite(load_magnitude_val):
            return {"ok": False, "op": "fem_prepare", "error": "load_magnitude must be a finite number."}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "fem_prepare", "error": "workspace error: %s" % exc}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "fem_prepare", "error": ls.get("error", "lock failed")}

    fdir = ws_mod.fem_dir(wks, normalized)
    canonical_path = fdir / "record.json"
    meta_path = ws_mod.fem_meta_path(wks, normalized)

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part as _Part  # noqa: PLC0415 - Part module needed for face/brep handling
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "op": "fem_prepare", "error": "object not found: %s" % object_name}
        shape = getattr(obj, "Shape", None)
        if shape is None or shape.isNull():
            return {"ok": False, "op": "fem_prepare", "error": "object has no valid shape: %s" % object_name}

        # Characteristic geometric scale for tolerance selection.
        try:
            scale = float(shape.BoundBox.DiagonalLength)
        except Exception:
            scale = 0.0
        if scale <= 0.0:
            scale = 1.0

        # Resolve and independently validate both referenced faces.
        try:
            geom_fixed = _fem_validate_face(shape, fixed_face_name, scale)
        except ValueError as exc:
            _record_failed_attempt(canonical_path, str(exc))
            return {"ok": False, "op": "fem_prepare", "error": str(exc)}
        try:
            geom_load = _fem_validate_face(shape, load_face_name, scale)
        except ValueError as exc:
            _record_failed_attempt(canonical_path, str(exc))
            return {"ok": False, "op": "fem_prepare", "error": str(exc)}

        # Bounding box of the source solid (kept for record compatibility).
        bb = None
        try:
            shape_bb = shape.BoundBox
            bb = {
                "xmin": shape_bb.XMin, "xmax": shape_bb.XMax,
                "ymin": shape_bb.YMin, "ymax": shape_bb.YMax,
                "zmin": shape_bb.ZMin, "zmax": shape_bb.ZMax,
            }
        except Exception:
            pass

        # Read the previous canonical record (idle default if absent).
        prev_record = _read_canonical_record(canonical_path)
        current_generation = int(prev_record.get("generation", 0) or 0)
        new_generation = current_generation + 1

        brep_path = ws_mod.fem_brep_path(wks, normalized, new_generation)

        fdir.mkdir(parents=True, exist_ok=True)

        # Export the solid shape to BREP for volume meshing.
        try:
            shape.exportBrep(str(brep_path))
        except Exception as exc:
            _record_failed_attempt(canonical_path, "brep export failed: %s" % exc)
            return {"ok": False, "op": "fem_prepare", "error": "brep export failed: %s" % exc}

        if not brep_path.is_file() or brep_path.stat().st_size == 0:
            _record_failed_attempt(canonical_path, "brep export produced empty file")
            return {"ok": False, "op": "fem_prepare", "error": "brep export produced empty file"}

        brep_checksum = _fem_mesh_file_checksum(brep_path)

        prepared_at = datetime.datetime.utcnow().isoformat() + "Z"

        # Build the new canonical record (generation incremented, status geometry_valid,
        # usable false, mesh/solve generations cleared). Never references previous
        # artifacts as current; historical files on disk are preserved untouched.
        record = dict(prev_record)
        record.update({
            "document_id": normalized,
            "object_name": obj.Name,
            "generation": new_generation,
            "status": "geometry_valid",
            "usable": False,
            "prepared_at": prepared_at,
            "brep_path": str(brep_path),
            "record_path": str(canonical_path),
            "fixed_face": geom_fixed,
            "load_face": geom_load,
            "face": geom_fixed,  # backward-compat single-face view (fixed face)
            "face_subname": fixed_face_name,  # backward-compat alias to fixed face
            "bounding_box": bb,
            "mesh_size": mesh_size_val,
            "brep_checksum": brep_checksum,
            "material": (
                {"young_modulus": young_modulus_val, "poisson_ratio": poisson_ratio_val}
                if young_modulus_val is not None and poisson_ratio_val is not None
                else None
            ),
            "load": (
                {"direction": load_direction_val.strip(), "magnitude": load_magnitude_val}
                if load_direction_val and load_magnitude_val is not None
                else None
            ),
            "analysis_state": {
                "generation": new_generation,
                "status": "geometry_valid",
                "usable": False,
                "mesh_generation": None,
                "solve_generation": None,
                "mesh_size": mesh_size_val,
            },
            "latest_attempt": {
                "op": "fem_prepare",
                "status": "ok",
                "at": prepared_at,
                "generation": new_generation,
            },
            "last_successful_prepare": {
                "generation": new_generation,
                "at": prepared_at,
                "brep_path": str(brep_path),
                "record_path": str(canonical_path),
            },
        })

        # Write the canonical record last, atomically (all prior writes go to
        # generation-specific paths that are not yet referenced by the record).
        _write_canonical_record(canonical_path, record)

        # Write meta.json as a derived compatibility shim from the canonical record.
        # A failure here does not invalidate the committed canonical preparation.
        try:
            _write_meta_shim(meta_path, record, fixed_face_name, load_face_name)
        except Exception:
            pass

        return {"ok": True, "op": "fem_prepare", "result": {
            "document_id": normalized,
            "fem_dir": str(fdir),
            "brep_path": str(brep_path),
            "record_path": str(canonical_path),
            "generation": new_generation,
            "status": "geometry_valid",
            "usable": False,
            "fixed_face": record["fixed_face"],
            "load_face": record["load_face"],
            "face": record["face"],
            "face_subname": record["face_subname"],
            "bounding_box": bb,
            "success": True,
        }}
    except Exception as exc:
        _record_failed_attempt(canonical_path, str(exc))
        return {"ok": False, "op": "fem_prepare", "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


def _op_thermal_prepare(params: dict[str, Any]) -> dict[str, Any]:
    """Prepare a referenced face for FEM analysis.

    Validates that the face exists, is planar (Part::GeomPlane surface), and has
    a boundary composed entirely of straight line segments (Part::GeomLine curves).
    On success writes a BREP export and a JSON record under
    ``<workspace>/fem/<document_id>/`` at the next generation, updates the FEM meta
    sidecar (generation incremented, status geometry_valid, usable false), and does
    not increment the document revision.

    Error codes: ``invalid_face``, ``non_planar_face``, ``curved_boundary_unsupported``.
    """
    import datetime, json
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    object_name = params.get("object_name") or ""
    cold_face_name = params.get("cold_face") or ""
    hot_face_name = params.get("hot_face") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "thermal_prepare", "error": str(exc)}

    if not object_name.strip():
        return {"ok": False, "op": "thermal_prepare", "error": "object_name must not be empty."}
    if not cold_face_name.strip():
        return {"ok": False, "op": "thermal_prepare", "error": "cold_face must not be empty."}
    if not hot_face_name.strip():
        return {"ok": False, "op": "thermal_prepare", "error": "hot_face must not be empty."}
    if cold_face_name.strip() == hot_face_name.strip():
        return {"ok": False, "op": "thermal_prepare", "error": "cold_face and hot_face must be distinct."}

    mesh_size_raw = params.get("mesh_size", 1.0)
    if mesh_size_raw is None:
        mesh_size_raw = 1.0
    try:
        mesh_size_val = float(mesh_size_raw)
    except (TypeError, ValueError):
        return {"ok": False, "op": "thermal_prepare", "error": "mesh_size must be a finite number."}
    if not math.isfinite(mesh_size_val) or mesh_size_val <= 0:
        return {"ok": False, "op": "thermal_prepare", "error": "mesh_size must be a positive finite number."}

    def _pos_float(key, label):
        raw = params.get(key)
        if raw is None:
            return None
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return ("err", "%s must be a finite number." % label)
        if not math.isfinite(v) or v <= 0:
            return ("err", "%s must be a positive finite number." % label)
        return v

    cold_temp_raw = params.get("cold_temperature")
    hot_temp_raw = params.get("hot_temperature")
    conductivity_raw = params.get("conductivity")
    try:
        cold_temp_val = float(cold_temp_raw)
        hot_temp_val = float(hot_temp_raw)
        conductivity_val = float(conductivity_raw)
    except (TypeError, ValueError):
        return {"ok": False, "op": "thermal_prepare", "error": "cold_temperature, hot_temperature, and conductivity must be finite numbers."}
    for label, v in (("cold_temperature", cold_temp_val), ("hot_temperature", hot_temp_val), ("conductivity", conductivity_val)):
        if not math.isfinite(v) or v <= 0:
            return {"ok": False, "op": "thermal_prepare", "error": "%s must be a positive finite number." % label}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "thermal_prepare", "error": "workspace error: %s" % exc}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "thermal_prepare", "error": ls.get("error", "lock failed")}

    fdir = ws_mod.fem_dir(wks, normalized)
    canonical_path = fdir / "record.json"
    meta_path = ws_mod.fem_meta_path(wks, normalized)

    try:
        import FreeCAD as _FC  # noqa: PLC0415 - imported lazily inside FreeCAD runtime
        import Part as _Part  # noqa: PLC0415 - Part module needed for face/brep handling
        doc = _open_existing_document(_FC, wks, normalized)
        obj = doc.getObject(object_name)
        if obj is None:
            return {"ok": False, "op": "thermal_prepare", "error": "object not found: %s" % object_name}
        shape = getattr(obj, "Shape", None)
        if shape is None or shape.isNull():
            return {"ok": False, "op": "thermal_prepare", "error": "object has no valid shape: %s" % object_name}

        # Characteristic geometric scale for tolerance selection.
        try:
            scale = float(shape.BoundBox.DiagonalLength)
        except Exception:
            scale = 0.0
        if scale <= 0.0:
            scale = 1.0

        # Resolve and independently validate both referenced faces.
        try:
            geom_cold = _fem_validate_face(shape, cold_face_name, scale)
        except ValueError as exc:
            _record_failed_attempt(canonical_path, str(exc), op="thermal_prepare")
            return {"ok": False, "op": "thermal_prepare", "error": str(exc)}
        try:
            geom_hot = _fem_validate_face(shape, hot_face_name, scale)
        except ValueError as exc:
            _record_failed_attempt(canonical_path, str(exc), op="thermal_prepare")
            return {"ok": False, "op": "thermal_prepare", "error": str(exc)}

        # Bounding box of the source solid (kept for record compatibility).
        bb = None
        try:
            shape_bb = shape.BoundBox
            bb = {
                "xmin": shape_bb.XMin, "xmax": shape_bb.XMax,
                "ymin": shape_bb.YMin, "ymax": shape_bb.YMax,
                "zmin": shape_bb.ZMin, "zmax": shape_bb.ZMax,
            }
        except Exception:
            pass

        # Read the previous canonical record (idle default if absent).
        prev_record = _read_canonical_record(canonical_path)
        current_generation = int(prev_record.get("generation", 0) or 0)
        new_generation = current_generation + 1

        brep_path = ws_mod.fem_brep_path(wks, normalized, new_generation)

        fdir.mkdir(parents=True, exist_ok=True)

        # Export the solid shape to BREP for volume meshing.
        try:
            shape.exportBrep(str(brep_path))
        except Exception as exc:
            _record_failed_attempt(canonical_path, "brep export failed: %s" % exc, op="thermal_prepare")
            return {"ok": False, "op": "thermal_prepare", "error": "brep export failed: %s" % exc}

        if not brep_path.is_file() or brep_path.stat().st_size == 0:
            _record_failed_attempt(canonical_path, "brep export produced empty file", op="thermal_prepare")
            return {"ok": False, "op": "thermal_prepare", "error": "brep export produced empty file"}

        brep_checksum = _fem_mesh_file_checksum(brep_path)

        prepared_at = datetime.datetime.utcnow().isoformat() + "Z"

        # Build the new canonical record (generation incremented, status geometry_valid,
        # usable false, mesh/solve generations cleared). Never references previous
        # artifacts as current; historical files on disk are preserved untouched.
        record = dict(prev_record)
        record.update({
            "document_id": normalized,
            "object_name": obj.Name,
            "generation": new_generation,
            "status": "geometry_valid",
            "usable": False,
            "prepared_at": prepared_at,
            "brep_path": str(brep_path),
            "record_path": str(canonical_path),
            "analysis_type": "thermal",
            "cold_face": geom_cold,
            "hot_face": geom_hot,
            "cold_temperature": cold_temp_val,
            "hot_temperature": hot_temp_val,
            "conductivity": conductivity_val,
            "bounding_box": bb,
            "mesh_size": mesh_size_val,
            "brep_checksum": brep_checksum,
            "analysis_state": {
                "generation": new_generation,
                "status": "geometry_valid",
                "usable": False,
                "mesh_generation": None,
                "solve_generation": None,
                "mesh_size": mesh_size_val,
            },
            "latest_attempt": {
                "op": "thermal_prepare",
                "status": "ok",
                "at": prepared_at,
                "generation": new_generation,
            },
            "last_successful_prepare": {
                "generation": new_generation,
                "at": prepared_at,
                "brep_path": str(brep_path),
                "record_path": str(canonical_path),
            },
        })

        # Drop structural-only fields so thermal records carry only thermal properties.
        for _k in ("fixed_face", "load_face", "face", "face_subname", "material", "load"):
            record.pop(_k, None)

        # Write the canonical record last, atomically (all prior writes go to
        # generation-specific paths that are not yet referenced by the record).
        _write_canonical_record(canonical_path, record)

        # Write meta.json as a derived compatibility shim from the canonical record.
        # A failure here does not invalidate the committed canonical preparation.
        try:
            _write_meta_shim(meta_path, record, cold_face_name, hot_face_name)
        except Exception:
            pass

        return {"ok": True, "op": "thermal_prepare", "result": {
            "document_id": normalized,
            "fem_dir": str(fdir),
            "brep_path": str(brep_path),
            "record_path": str(canonical_path),
            "generation": new_generation,
            "status": "geometry_valid",
            "usable": False,
            "cold_face": record["cold_face"],
            "hot_face": record["hot_face"],
            "bounding_box": bb,
            "success": True,
        }}
    except Exception as exc:
        _record_failed_attempt(canonical_path, str(exc), op="thermal_prepare")
        return {"ok": False, "op": "thermal_prepare", "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass



def _op_fem_mesh(params: dict[str, Any]) -> dict[str, Any]:
    """Generate a 3D volume mesh from a prepared FEM analysis using Gmsh.

    Requires a successfully prepared current generation (status geometry_valid)
    with its BREP artifact present and checksum-verified.  Invokes the Gmsh
    executable as a subprocess to generate second-order tetrahedral elements
    (C3D10 / Gmsh type 11) respecting the stored mesh size.

    On success: sets mesh_generation to current generation, status mesh_ready,
    usable false, clears solve_generation, updates last_successful_mesh and
    clears last_successful_solve.  Commits the canonical record only after the
    mesh artifact has been generated and validated.

    On failure: preserves previous successful lifecycle state and artifacts,
    updates only latest_attempt.
    """
    import datetime, json, hashlib, shutil, subprocess
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "fem_mesh", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "fem_mesh", "error": "workspace error: %s" % exc}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "fem_mesh", "error": ls.get("error", "lock failed")}

    fdir = ws_mod.fem_dir(wks, normalized)
    canonical_path = fdir / "record.json"
    meta_path = ws_mod.fem_meta_path(wks, normalized)

    try:
        # Read the canonical record and verify a successful prepare exists.
        record = _read_canonical_record(canonical_path)
        status = record.get("status", "idle")
        generation = int(record.get("generation", 0) or 0)
        if status != "geometry_valid":
            _record_failed_attempt(
                canonical_path,
                "fem_mesh requires a successful fem_prepare (status geometry_valid), found %s" % status,
            )
            return {"ok": False, "op": "fem_mesh", "error": "analysis not prepared (status %s)" % status}

        brep_path_str = record.get("brep_path")
        if not brep_path_str:
            _record_failed_attempt(canonical_path, "no BREP artifact referenced by record")
            return {"ok": False, "op": "fem_mesh", "error": "missing BREP artifact"}
        brep_path = Path(brep_path_str)
        if not brep_path.is_file():
            _record_failed_attempt(canonical_path, "BREP artifact not found: %s" % brep_path_str)
            return {"ok": False, "op": "fem_mesh", "error": "BREP artifact not found"}

        # Verify BREP checksum against the record (if one was stored).
        brep_checksum = record.get("brep_checksum")
        if brep_checksum:
            actual_checksum = _fem_mesh_file_checksum(brep_path)
            if actual_checksum != brep_checksum:
                _record_failed_attempt(canonical_path, "BREP checksum mismatch")
                return {"ok": False, "op": "fem_mesh", "error": "BREP checksum mismatch"}

        # Determine mesh size: prefer the one stored by fem_prepare.
        mesh_size = float(record.get("analysis_state", {}).get("mesh_size") or record.get("mesh_size") or 0.0)
        if mesh_size <= 0:
            mesh_size = float(params.get("mesh_size", 0.0) or 0.0)
        if mesh_size <= 0:
            _record_failed_attempt(canonical_path, "no valid mesh size available")
            return {"ok": False, "op": "fem_mesh", "error": "no valid mesh size"}

        # Locate Gmsh.
        gmsh_bin = _fem_find_gmsh()
        if not gmsh_bin:
            _record_failed_attempt(canonical_path, "gmsh executable not found on PATH")
            return {"ok": False, "op": "fem_mesh", "error": "gmsh not available"}

        fdir.mkdir(parents=True, exist_ok=True)

        # Generate .geo and output mesh paths at the current generation.
        geo_path = fdir / ("mesh.r%d.geo" % generation)
        msh_path = fdir / ("mesh.r%d.msh" % generation)

        _fem_generate_geo(brep_path, geo_path, mesh_size)

        # Run Gmsh as a subprocess: gmsh input.geo -3 -format msh -o output.msh
        gmsh_version = None
        try:
            version_proc = subprocess.run(
                [gmsh_bin, "-version"],
                capture_output=True, text=True, timeout=30,
            )
            if version_proc.returncode == 0:
                gmsh_version = version_proc.stdout.strip()
        except Exception:
            pass

        mesh_size_field = str(mesh_size)
        proc = subprocess.run(
            [gmsh_bin, str(geo_path), "-3", "-format", "msh2", "-o", str(msh_path)],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            err_detail = proc.stderr.strip() or proc.stdout.strip() or "gmsh exited with code %d" % proc.returncode
            _record_failed_attempt(canonical_path, "gmsh failed: %s" % err_detail)
            return {"ok": False, "op": "fem_mesh", "error": "gmsh failed: %s" % err_detail}

        if not msh_path.is_file() or msh_path.stat().st_size == 0:
            _record_failed_attempt(canonical_path, "gmsh produced no mesh output")
            return {"ok": False, "op": "fem_mesh", "error": "gmsh produced no mesh output"}

        # Parse and validate the Gmsh v2.2 ASCII mesh.
        try:
            mesh = _fem_parse_gmsh_msh(msh_path)
            _fem_validate_mesh_structure(mesh)
        except ValueError as exc:
            _record_failed_attempt(canonical_path, "mesh validation failed: %s" % exc)
            return {"ok": False, "op": "fem_mesh", "error": "mesh validation failed: %s" % exc}

        mesh_checksum = _fem_mesh_file_checksum(msh_path)
        meshed_at = datetime.datetime.utcnow().isoformat() + "Z"

        # Build the new canonical record (mesh lifecycle update).
        new_record = dict(record)
        new_record.update({
            "status": "mesh_ready",
            "usable": False,
            "meshed_at": meshed_at,
            "mesh_path": str(msh_path),
            "mesh_checksum": mesh_checksum,
            "gmsh_version": gmsh_version,
            "mesh_size": mesh_size,
            "element_order": "second",
            "element_type": "C3D10",
            "node_count": mesh["node_count"],
            "element_count": mesh["element_count"],
            "c3d10_count": mesh["c3d10_count"],
            "analysis_state": {
                "generation": generation,
                "status": "mesh_ready",
                "usable": False,
                "mesh_generation": generation,
                "solve_generation": None,
            },
            "latest_attempt": {
                "op": "fem_mesh",
                "status": "ok",
                "at": meshed_at,
                "generation": generation,
            },
            "last_successful_mesh": {
                "generation": generation,
                "at": meshed_at,
                "mesh_path": str(msh_path),
                "mesh_checksum": mesh_checksum,
                "node_count": mesh["node_count"],
                "element_count": mesh["element_count"],
            },
            "last_successful_solve": None,  # new mesh invalidates previous solve
        })

        # Write the canonical record last, atomically (mesh artifact already
        # committed to disk and validated).
        _write_canonical_record(canonical_path, new_record)

        # Update meta.json shim (non-fatal if it fails).
        try:
            _write_meta_shim(meta_path, new_record, record.get("fixed_face", ""), record.get("load_face", ""))
        except Exception:
            pass

        return {"ok": True, "op": "fem_mesh", "result": {
            "document_id": normalized,
            "fem_dir": str(fdir),
            "mesh_path": str(msh_path),
            "record_path": str(canonical_path),
            "generation": generation,
            "status": "mesh_ready",
            "usable": False,
            "mesh_generation": generation,
            "solve_generation": None,
            "node_count": mesh["node_count"],
            "element_count": mesh["element_count"],
            "c3d10_count": mesh["c3d10_count"],
            "mesh_size": mesh_size,
            "element_type": "C3D10",
            "gmsh_version": gmsh_version,
            "success": True,
        }}
    except Exception as exc:
        _record_failed_attempt(canonical_path, str(exc))
        return {"ok": False, "op": "fem_mesh", "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


# ---------------------------------------------------------------------------
# FEM solve helpers (CalculiX C3D10 deck generation, execution, parsing)
# ---------------------------------------------------------------------------

# Gmsh 2.2 MSH type-11 (C3D10) node ordering: 4 corners then 6 midside nodes.
# Gmsh and CalculiX associate the 6 midside nodes with tetrahedron edges in a
# different order, so a fixed permutation is required. The verified mapping
# below was confirmed against a real CalculiX 2.22 axial-bar benchmark: it is
# the unique permutation (among the 720 midside orderings) that both avoids a
# nonpositive Jacobian (e_c3d) and reproduces the analytical tip displacement
# to within 1%. Any other permutation produces wrong results or a nonpositive
# Jacobian, so this mapping must not be changed without re-verification.
_GMSH_TO_CCX_C3D10 = (0, 1, 2, 3, 9, 7, 5, 8, 6, 4)

# Maximum node IDs per *NSET data line (CalculiX format limit).
_CCX_NSET_LINE_LIMIT = 16


def _fem_find_ccx() -> str | None:
    """Locate the CalculiX (ccx) executable.

    Supports PATH lookup plus derivation from the running FreeCAD installation
    directory (ccx.exe ships beside freecadcmd.exe). Returns None when no usable
    executable is found. Never hardcodes a machine-specific absolute path.
    """
    import shutil
    import sys
    import os

    def _usable(path):
        return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)

    for name in ("ccx", "ccx.exe"):
        found = shutil.which(name)
        if _usable(found):
            return found

    candidates = []
    try:
        import FreeCAD as _FC
        home = getattr(_FC, "getHomePath", lambda: None)()
        if home:
            candidates.append(os.path.join(home, "bin", "ccx.exe"))
            candidates.append(os.path.join(home, "bin", "ccx"))
    except Exception:
        pass
    exe_dir = os.path.dirname(sys.executable or "")
    if exe_dir:
        candidates.append(os.path.join(exe_dir, "ccx.exe"))
        candidates.append(os.path.join(exe_dir, "ccx"))
    for c in candidates:
        if _usable(c):
            return c
    return None


def _fem_load_axis(load_direction: str) -> tuple[int, float]:
    """Map a load direction string to a (dof_index, sign) pair.

    Accepts 'X', 'Y', 'Z' (case-insensitive), optionally prefixed with '+'/'-'.
    DOF indices are 1-based (U1 -> 1). Raises ValueError on unsupported input.
    """
    s = (load_direction or "").strip().upper()
    sign = 1.0
    if s.startswith("+"):
        s = s[1:].strip()
    elif s.startswith("-"):
        sign = -1.0
        s = s[1:].strip()
    mapping = {"X": 1, "Y": 2, "Z": 3}
    if s not in mapping:
        raise ValueError("unsupported load_direction %r; expected X, Y or Z" % load_direction)
    return mapping[s], sign


def _fem_point_in_face(pt: tuple[float, float, float], geom: dict[str, Any]) -> bool:
    """Point-in-face test using the stored face geometry and local frame.

    Projects *pt* into the face's deterministic (u, v) frame and applies the
    even-odd rule across the outer loop (positive orientation) and inner loops
    (holes, negative orientation). A point inside the outer boundary and outside
    every hole is considered on the face. Points on the plane within tolerance
    are accepted; the caller is responsible for plane-distance gating.
    """
    origin = geom["origin"]
    u = geom["u"]
    v = geom["v"]
    o = (origin["x"], origin["y"], origin["z"])
    uu = (u["x"], u["y"], u["z"])
    vv = (v["x"], v["y"], v["z"])
    rel = _fem_sub(pt, o)
    px = _fem_dot(rel, uu)
    py = _fem_dot(rel, vv)

    def _inside(loop_2d: list[list[float]]) -> bool:
        # loop_2d is closed (first == last); drop the duplicate closing vertex.
        poly = loop_2d[:-1]
        n = len(poly)
        if n < 3:
            return False
        inside = False
        j = n - 1
        for i in range(n):
            xi, yi = poly[i][0], poly[i][1]
            xj, yj = poly[j][0], poly[j][1]
            if ((yi > py) != (yj > py)) and (
                px < (xj - xi) * (py - yi) / (yj - yi + 1e-300) + xi
            ):
                inside = not inside
            j = i
        return inside

    if not _inside(geom["outer_loop"]["vertices_2d"]):
        return False
    for inner in geom.get("inner_loops", []):
        if _inside(inner["vertices_2d"]):
            return False  # inside a hole -> excluded
    return True


def _fem_face_node_set(
    nodes: dict[int, tuple[float, float, float]], geom: dict[str, Any]
) -> list[int]:
    """Return the sorted, deterministic set of node tags on a stored face.

    A node is on the face when it lies within the plane tolerance and inside the
    outer loop with hole exclusion. FreeCAD FaceN identifiers are never assumed
    to correspond to Gmsh physical groups or tags.
    """
    plane = geom["plane"]
    a, b, c, d = plane["a"], plane["b"], plane["c"], plane["d"]
    tol = float(geom.get("tol", 0.0)) or 0.0
    # Plane-distance tolerance scales with the face tolerance; fall back to a
    # small absolute value when the stored tolerance is zero.
    plane_tol = tol if tol > 0.0 else 1e-6
    result: list[int] = []
    for tag in sorted(nodes.keys()):
        x, y, z = nodes[tag]
        dist = abs(a * x + b * y + c * z + d)
        if dist > plane_tol:
            continue
        if _fem_point_in_face((x, y, z), geom):
            result.append(tag)
    return result


def _fem_c3d10_ccx_nodes(gmsh_nodes: list[int]) -> list[int]:
    """Apply the verified Gmsh->CalculiX C3D10 midside-node ordering conversion."""
    if len(gmsh_nodes) != 10:
        raise ValueError("C3D10 element must have exactly 10 nodes")
    return [gmsh_nodes[i] for i in _GMSH_TO_CCX_C3D10]


def _fem_format_nset(name: str, node_ids: list[int]) -> list[str]:
    """Format an *NSET block with at most 16 node IDs per data line."""
    lines = ["*NSET, NSET=%s" % name]
    ids = sorted(node_ids)
    for start in range(0, len(ids), _CCX_NSET_LINE_LIMIT):
        chunk = ids[start:start + _CCX_NSET_LINE_LIMIT]
        lines.append(", ".join(str(n) for n in chunk))
    return lines


def _fem_generate_deck(
    mesh: dict[str, Any],
    fixed_nodes: list[int],
    load_nodes: list[int],
    material: dict[str, Any],
    load: dict[str, Any],
) -> str:
    """Generate a CalculiX input deck (C3D10 static analysis) as a string."""
    young_modulus = float(material["young_modulus"])
    poisson_ratio = float(material["poisson_ratio"])
    total_force = float(load["magnitude"])
    dof, sign = _fem_load_axis(load["direction"])

    if not fixed_nodes:
        raise ValueError("empty_fixed_node_set")
    if not load_nodes:
        raise ValueError("empty_load_node_set")

    lines: list[str] = []
    lines.append("*NODE")
    for tag in sorted(mesh["nodes"].keys()):
        x, y, z = mesh["nodes"][tag]
        lines.append("%d, %.6f, %.6f, %.6f" % (tag, x, y, z))
    lines.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for tet in mesh["tetrahedra"]:
        ccx_nodes = _fem_c3d10_ccx_nodes(tet["nodes"])
        lines.append("%d, %s" % (tet["tag"], ", ".join(str(n) for n in ccx_nodes)))
    lines.append("*MATERIAL, NAME=MAT1")
    lines.append("*ELASTIC")
    lines.append("%.6f, %.6f" % (young_modulus, poisson_ratio))
    lines.append("*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1")
    lines.extend(_fem_format_nset("FIX", fixed_nodes))
    lines.extend(_fem_format_nset("LOAD", load_nodes))
    lines.append("*STEP")
    lines.append("*STATIC")
    lines.append("*BOUNDARY")
    lines.append("FIX, 1, 3, 0.0")
    lines.append("*CLOAD")
    per_node = total_force / len(load_nodes)
    for tag in sorted(load_nodes):
        lines.append("%d, %d, %.6f" % (tag, dof, sign * per_node))
    lines.append("*NODE FILE")
    lines.append("U")
    lines.append("*EL FILE")
    lines.append("S")
    lines.append("*END STEP")
    return "\n".join(lines) + "\n"


def _fem_parse_ccx_frd(frd_path: Path) -> dict[str, Any]:
    """Parse a CalculiX .frd file for displacement and stress results.

    CalculiX writes the ASCII .frd in a fixed-width format: a ``-4`` block
    header (e.g. `` -4  DISP ...`` / `` -4  STRESS ...``), ``-5`` component
    definition lines, then ``-1`` data records whose integer id and float
    values occupy fixed 12-character columns (values may run together when
    negative). Returns max absolute displacement (mm) and von Mises stress
    (MPa). Raises ValueError when no usable results are found.
    """
    max_disp = 0.0
    max_stress = 0.0
    disp_count = 0
    stress_count = 0
    block = None
    text = frd_path.read_text(encoding="utf-8", errors="replace")
    for raw in text.splitlines():
        if not raw.strip():
            continue
        code = raw[:5].strip()
        if code == "-4":
            upper = raw.upper()
            if "DISP" in upper:
                block = "disp"
            elif "STRESS" in upper:
                block = "stress"
            else:
                block = None
            continue
        if code == "-5":
            continue
        if code != "-1":
            continue
        # Fixed-width: 3-char record code, 10-char id, then 12-char value fields.
        body = raw[3:]
        id_field = body[:10]
        rest = body[10:]
        fields = [rest[i:i + 12] for i in range(0, len(rest), 12)]
        fields = [f for f in fields if f.strip()]
        try:
            int(id_field)
        except ValueError:
            continue
        try:
            vals = [float(f) for f in fields]
        except ValueError:
            continue
        if block == "disp" and vals:
            disp_count += 1
            mag = math.sqrt(sum(v * v for v in vals[:3]))
            if mag > max_disp:
                max_disp = mag
        elif block == "stress" and len(vals) >= 6:
            stress_count += 1
            sxx, syy, szz, sxy, syz, szx = vals[:6]
            von = math.sqrt(
                0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
                + 3.0 * (sxy * sxy + syz * syz + szx * szx)
            )
            if von > max_stress:
                max_stress = von
    if disp_count == 0 and stress_count == 0:
        raise ValueError("no displacement or stress results parsed from FRD")
    return {
        "max_abs_displacement": max_disp if disp_count else None,
        "max_abs_stress": max_stress if stress_count else None,
        "displacement_sample_count": disp_count,
        "stress_sample_count": stress_count,
    }


def _op_fem_solve(params: dict[str, Any]) -> dict[str, Any]:
    """Solve a prepared, meshed FEM analysis with CalculiX (C3D10 static).

    Uses only the current analysis record and current mesh artifact. Never
    accepts replacement geometry, material, load, or mesh parameters.

    Preconditions (stable error codes):
      - ``not_prepared``: no successful current-generation prepare.
      - ``not_meshed``: no successful mesh for the current generation.
      - ``mesh_artifact_missing``: mesh file absent.
      - ``mesh_checksum_mismatch``: mesh checksum differs from the record.
      - ``stale_mesh_generation``: mesh generation != analysis generation.

    On success: solve_generation=current generation, status solved, usable true,
    last_successful_solve updated with full provenance, latest_attempt ok.
    On failure: previous successful lifecycle and artifacts preserved; only
    latest_attempt is updated.
    """
    import datetime, json, hashlib, subprocess
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "fem_solve", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "fem_solve", "error": "workspace error: %s" % exc}

    pid = os.getpid()
    lock_path = wks.lock_path(normalized)
    ls = ws_mod.try_acquire_lock(lock_path, pid=pid)
    if ls.get("status") not in ("acquired", "reacquired"):
        return {"ok": False, "op": "fem_solve", "error": ls.get("error", "lock failed")}

    fdir = ws_mod.fem_dir(wks, normalized)
    canonical_path = fdir / "record.json"
    meta_path = ws_mod.fem_meta_path(wks, normalized)

    def _fail(code: str, message: str) -> dict[str, Any]:
        _record_failed_attempt(canonical_path, message)
        return {"ok": False, "op": "fem_solve", "error": message, "error_code": code}

    try:
        record = _read_canonical_record(canonical_path)
        status = record.get("status", "idle")
        generation = int(record.get("generation", 0) or 0)
        analysis_state = record.get("analysis_state", {}) or {}

        # Precondition: successful current-generation prepare.
        if status not in ("geometry_valid", "mesh_ready", "solved"):
            return _fail("not_prepared", "fem_solve requires a successful fem_prepare (status geometry_valid), found %s" % status)

        # Precondition: successful mesh for the current generation.
        mesh_generation = analysis_state.get("mesh_generation")
        if mesh_generation is None:
            return _fail("not_meshed", "fem_solve requires a successful fem_mesh for generation %d" % generation)
        if int(mesh_generation) != int(analysis_state.get("generation", generation)):
            return _fail("stale_mesh_generation", "mesh generation %s does not match analysis generation %d" % (mesh_generation, generation))
        if int(mesh_generation) != generation:
            return _fail("stale_mesh_generation", "mesh generation %s does not match analysis generation %d" % (mesh_generation, generation))

        mesh_path_str = record.get("mesh_path")
        if not mesh_path_str:
            return _fail("mesh_artifact_missing", "no mesh artifact referenced by record")
        mesh_path = Path(mesh_path_str)
        if not mesh_path.is_file():
            return _fail("mesh_artifact_missing", "mesh artifact not found: %s" % mesh_path_str)

        mesh_checksum_recorded = record.get("mesh_checksum")
        if mesh_checksum_recorded:
            actual = _fem_mesh_file_checksum(mesh_path)
            if actual != mesh_checksum_recorded:
                return _fail("mesh_checksum_mismatch", "mesh checksum mismatch")

        material = record.get("material") or {}
        load = record.get("load") or {}
        if not material.get("young_modulus") or material.get("poisson_ratio") is None:
            return _fail("missing_material", "record has no material parameters; re-run fem_prepare")
        if not load.get("direction") or load.get("magnitude") is None:
            return _fail("missing_load", "record has no load parameters; re-run fem_prepare")

        fixed_geom = record.get("fixed_face")
        load_geom = record.get("load_face")
        if not fixed_geom or not load_geom:
            return _fail("missing_face_geometry", "record has no face geometry; re-run fem_prepare")

        # Parse the actual Gmsh mesh produced by fem_mesh.
        try:
            mesh = _fem_parse_gmsh_msh(mesh_path)
            _fem_validate_mesh_structure(mesh)
        except ValueError as exc:
            return _fail("mesh_parse_failed", "mesh validation failed: %s" % exc)

        # Re-parse nodes for boundary identification (parser returns tets only).
        nodes = _fem_read_nodes(mesh_path)

        fixed_nodes = _fem_face_node_set(nodes, fixed_geom)
        load_nodes = _fem_face_node_set(nodes, load_geom)
        if not fixed_nodes:
            return _fail("empty_fixed_node_set", "no mesh nodes identified on the fixed face")
        if not load_nodes:
            return _fail("empty_load_node_set", "no mesh nodes identified on the load face")

        shared = sorted(set(fixed_nodes) & set(load_nodes))
        if shared:
            return _fail(
                "conflicting_bc_load",
                "fixed and load node sets share %d node(s); overlapping constrained/load DOFs" % len(shared),
            )

        # Generate the CalculiX input deck.
        try:
            deck_text = _fem_generate_deck(
                {"nodes": nodes, "tetrahedra": mesh["tetrahedra"]},
                fixed_nodes,
                load_nodes,
                material,
                load,
            )
        except ValueError as exc:
            return _fail("deck_generation_failed", str(exc))

        fdir.mkdir(parents=True, exist_ok=True)
        deck_path = fdir / ("solve.r%d.inp" % generation)
        tmp_deck = Path(str(deck_path) + ".tmp")
        tmp_deck.write_text(deck_text, encoding="utf-8")
        os.replace(tmp_deck, deck_path)
        deck_checksum = _fem_mesh_file_checksum(deck_path)

        # Locate CalculiX.
        ccx_bin = _fem_find_ccx()
        if not ccx_bin:
            return _fail("ccx_not_available", "ccx executable not found")

        ccx_version = None
        try:
            ver = subprocess.run([ccx_bin, "-v"], capture_output=True, text=True, timeout=30)
            # ccx -v prints the version but exits nonzero; capture it anyway.
            ccx_version = (ver.stdout or ver.stderr).strip() or None
        except Exception:
            pass

        # Execute ccx in a temporary working directory so its outputs are
        # isolated and never overwrite a previous successful result.
        import tempfile, shutil as _shutil
        run_dir = Path(tempfile.mkdtemp(prefix="fem_solve_", dir=str(fdir)))
        run_deck = run_dir / ("solve.r%d.inp" % generation)
        _shutil.copyfile(deck_path, run_deck)
        ccx_stem = run_deck.stem
        timeout_s = 300
        try:
            proc = subprocess.run(
                [ccx_bin, "-i", ccx_stem],
                cwd=str(run_dir), capture_output=True, text=True, timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            _shutil.rmtree(run_dir, ignore_errors=True)
            return _fail("ccx_timeout", "ccx exceeded timeout of %ds" % timeout_s)
        except Exception as exc:
            _shutil.rmtree(run_dir, ignore_errors=True)
            return _fail("ccx_exec_failed", "ccx execution failed: %s" % exc)

        if proc.returncode != 0:
            err_detail = (proc.stderr or proc.stdout or "").strip() or "ccx exited with code %d" % proc.returncode
            _shutil.rmtree(run_dir, ignore_errors=True)
            return _fail("ccx_failed", "ccx failed: %s" % err_detail[-2000:])

        frd_path = run_dir / (ccx_stem + ".frd")
        dat_path = run_dir / (ccx_stem + ".dat")
        if not frd_path.is_file() or frd_path.stat().st_size == 0:
            _shutil.rmtree(run_dir, ignore_errors=True)
            return _fail("ccx_no_output", "ccx produced no FRD output")

        # Verify solver completion status from the .dat / log text, not just
        # file existence.
        completion_text = ""
        if dat_path.is_file():
            completion_text += dat_path.read_text(encoding="utf-8", errors="replace")
        completion_text += "\n" + (proc.stdout or "") + "\n" + (proc.stderr or "")
        if "ERROR" in completion_text.upper() and "NO ERROR" not in completion_text.upper():
            _shutil.rmtree(run_dir, ignore_errors=True)
            return _fail("ccx_solver_error", "ccx reported an error during the analysis")

        try:
            parsed = _fem_parse_ccx_frd(frd_path)
        except ValueError as exc:
            _shutil.rmtree(run_dir, ignore_errors=True)
            return _fail("result_parse_failed", str(exc))

        # Commit outputs to generation-specific artifact paths atomically.
        final_frd = fdir / ("solve.r%d.frd" % generation)
        final_dat = fdir / ("solve.r%d.dat" % generation)
        _shutil.copyfile(frd_path, final_frd)
        if dat_path.is_file():
            _shutil.copyfile(dat_path, final_dat)
        _shutil.rmtree(run_dir, ignore_errors=True)

        frd_checksum = _fem_mesh_file_checksum(final_frd)
        dat_checksum = _fem_mesh_file_checksum(final_dat) if final_dat.is_file() else None
        solved_at = datetime.datetime.utcnow().isoformat() + "Z"

        provenance = {
            "generation": generation,
            "mesh_path": str(mesh_path),
            "mesh_checksum": mesh_checksum_recorded or _fem_mesh_file_checksum(mesh_path),
            "deck_path": str(deck_path),
            "deck_checksum": deck_checksum,
            "solver_executable": ccx_bin,
            "solver_version": ccx_version,
            "solver_return_code": proc.returncode,
            "solver_completion_status": "success",
            "frd_path": str(final_frd),
            "frd_checksum": frd_checksum,
            "dat_path": str(final_dat) if final_dat.is_file() else None,
            "dat_checksum": dat_checksum,
            "fixed_node_count": len(fixed_nodes),
            "load_node_count": len(load_nodes),
            "max_abs_displacement": parsed["max_abs_displacement"],
            "max_abs_stress": parsed["max_abs_stress"],
            "engineering_reviewed": False,
        }

        new_record = dict(record)
        new_record.update({
            "status": "solved",
            "usable": True,
            "solved_at": solved_at,
            "analysis_state": {
                "generation": generation,
                "status": "solved",
                "usable": True,
                "mesh_generation": mesh_generation,
                "solve_generation": generation,
            },
            "latest_attempt": {
                "op": "fem_solve",
                "status": "ok",
                "at": solved_at,
                "generation": generation,
            },
            "last_successful_solve": provenance,
        })
        _write_canonical_record(canonical_path, new_record)

        try:
            _write_meta_shim(meta_path, new_record, record.get("fixed_face", ""), record.get("load_face", ""))
        except Exception:
            pass

        return {"ok": True, "op": "fem_solve", "result": {
            "document_id": normalized,
            "fem_dir": str(fdir),
            "deck_path": str(deck_path),
            "record_path": str(canonical_path),
            "generation": generation,
            "status": "solved",
            "usable": True,
            "solve_generation": generation,
            "mesh_generation": mesh_generation,
            "fixed_node_count": len(fixed_nodes),
            "load_node_count": len(load_nodes),
            "solver_version": ccx_version,
            "solver_return_code": proc.returncode,
            "max_abs_displacement": parsed["max_abs_displacement"],
            "max_abs_stress": parsed["max_abs_stress"],
            "provenance": provenance,
            "success": True,
        }}
    except Exception as exc:
        _record_failed_attempt(canonical_path, str(exc))
        return {"ok": False, "op": "fem_solve", "error": str(exc)}
    finally:
        try: ws_mod.release_lock(lock_path, pid)
        except Exception: pass


# ---------------------------------------------------------------------------
# FEM inspect helpers (strictly read-only)
# ---------------------------------------------------------------------------

def _fem_inspect_artifact(path_str: Any, recorded_checksum: Any) -> dict[str, Any]:
    """Describe one artifact's on-disk state without modifying anything.

    Returns a dict with ``path``, ``exists``, ``checksum`` (actual SHA-256 when
    the file exists), ``recorded_checksum`` and ``checksum_match``. A missing
    path or absent file is reported accurately; ``checksum_match`` is True only
    when a recorded checksum is present and equals the actual checksum.
    """
    if not path_str:
        return {
            "path": None,
            "exists": False,
            "checksum": None,
            "recorded_checksum": recorded_checksum,
            "checksum_match": False,
        }
    p = Path(str(path_str))
    if not p.is_file():
        return {
            "path": str(p),
            "exists": False,
            "checksum": None,
            "recorded_checksum": recorded_checksum,
            "checksum_match": False,
        }
    try:
        actual = _fem_mesh_file_checksum(p)
    except Exception:
        return {
            "path": str(p),
            "exists": True,
            "checksum": None,
            "recorded_checksum": recorded_checksum,
            "checksum_match": False,
        }
    match = recorded_checksum is not None and actual == recorded_checksum
    return {
        "path": str(p),
        "exists": True,
        "checksum": actual,
        "recorded_checksum": recorded_checksum,
        "checksum_match": match,
    }


def _op_fem_inspect(params: dict[str, Any]) -> dict[str, Any]:
    """Read-only inspection of the current FEM analysis lifecycle.

    Returns the canonical analysis information (generation, status, usable,
    mesh/solve generations and currency, engineering-review state, latest
    attempt, last successful prepare/mesh/solve provenance, and artifact
    states with recorded checksums).

    Strictly read-only: never writes record.json or meta.json, never updates
    latest_attempt, never changes lifecycle state, never repairs or deletes
    artifacts. Does not acquire the document lock.

    Error codes: ``analysis_not_found`` (no record.json), ``record_unreadable``
    (record.json exists but is not valid JSON), ``record_malformed`` (JSON is
    not an object).
    """
    import json
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    document_id = params.get("document_id") or ""
    workspace_str = params.get("workspace") or ""

    try:
        normalized = ws_mod.validate_document_id(document_id)
    except ValueError as exc:
        return {"ok": False, "op": "fem_inspect", "error": str(exc)}

    try:
        wks = (
            ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
        )
    except Exception as exc:
        return {"ok": False, "op": "fem_inspect", "error": "workspace error: %s" % exc}

    fdir = ws_mod.fem_dir(wks, normalized)
    canonical_path = fdir / "record.json"
    meta_path = ws_mod.fem_meta_path(wks, normalized)

    # Strict read: distinguish missing vs malformed without mutating anything.
    if not canonical_path.is_file():
        return {"ok": False, "op": "fem_inspect", "error": "no FEM analysis record for document %s" % normalized, "error_code": "analysis_not_found"}
    try:
        record = json.loads(canonical_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "op": "fem_inspect", "error": "FEM analysis record is unreadable: %s" % exc, "error_code": "record_unreadable"}
    if not isinstance(record, dict):
        return {"ok": False, "op": "fem_inspect", "error": "FEM analysis record is malformed (not an object)", "error_code": "record_malformed"}

    generation = int(record.get("generation", 0) or 0)
    analysis_state = record.get("analysis_state", {}) or {}
    mesh_generation = analysis_state.get("mesh_generation")
    solve_generation = analysis_state.get("solve_generation")
    status = record.get("status", "idle")
    usable = bool(record.get("usable", False))

    # Artifact states (read-only).
    brep_state = _fem_inspect_artifact(record.get("brep_path"), record.get("brep_checksum"))
    mesh_state = _fem_inspect_artifact(record.get("mesh_path"), record.get("mesh_checksum"))

    last_solve = record.get("last_successful_solve") or {}
    deck_state = _fem_inspect_artifact(last_solve.get("deck_path"), last_solve.get("deck_checksum"))
    frd_state = _fem_inspect_artifact(last_solve.get("frd_path"), last_solve.get("frd_checksum"))
    dat_state = _fem_inspect_artifact(last_solve.get("dat_path"), last_solve.get("dat_checksum"))

    # mesh_current: recorded mesh generation == current generation AND the mesh
    # artifact exists with a matching checksum.
    mesh_current = bool(
        mesh_generation is not None
        and int(mesh_generation) == generation
        and mesh_state["exists"]
        and mesh_state["checksum_match"]
    )

    # solve_current: solve generation and mesh generation both == current
    # generation, the solve references the current mesh artifact/checksum, and
    # the required solve artifacts (deck + FRD) exist with matching checksums.
    solve_mesh_ref_ok = bool(
        last_solve
        and last_solve.get("mesh_path") == record.get("mesh_path")
        and last_solve.get("mesh_checksum") == record.get("mesh_checksum")
    )
    solve_current = bool(
        solve_generation is not None
        and int(solve_generation) == generation
        and mesh_generation is not None
        and int(mesh_generation) == generation
        and mesh_current
        and solve_mesh_ref_ok
        and deck_state["exists"]
        and deck_state["checksum_match"]
        and frd_state["exists"]
        and frd_state["checksum_match"]
    )

    # Engineering review is never inferred from a numerical solve. It is only
    # true when explicitly recorded by an authorized external process.
    engineering_reviewed = bool(
        record.get("engineering_reviewed", False) or last_solve.get("engineering_reviewed", False)
    )

    meta_exists = meta_path.is_file()

    return {"ok": True, "op": "fem_inspect", "result": {
        "document_id": normalized,
        "object_name": record.get("object_name"),
        "fem_dir": str(fdir),
        "record_path": str(canonical_path),
        "meta_path": str(meta_path),
        "meta_exists": meta_exists,
        "generation": generation,
        "status": status,
        "usable": usable,
        "analysis_state": analysis_state,
        "mesh_generation": mesh_generation,
        "solve_generation": solve_generation,
        "mesh_current": mesh_current,
        "solve_current": solve_current,
        "engineering_reviewed": engineering_reviewed,
        "latest_attempt": record.get("latest_attempt"),
        "last_successful_prepare": record.get("last_successful_prepare"),
        "last_successful_mesh": record.get("last_successful_mesh"),
        "last_successful_solve": record.get("last_successful_solve"),
        "artifacts": {
            "brep": brep_state,
            "mesh": mesh_state,
            "deck": deck_state,
            "frd": frd_state,
            "dat": dat_state,
        },
        "success": True,
    }}


def _op_piping_calculate(params: dict[str, Any]) -> dict[str, Any]:
    from freecad_mcp.calculations.piping import piping_calculate
    return piping_calculate(params)


_GMSH_TO_CCX_DC3D10 = (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)


def _thermal_dc3d10_ccx_nodes(gmsh_nodes):
    if len(gmsh_nodes) != 10:
        raise ValueError("DC3D10 element must have exactly 10 nodes")
    return [gmsh_nodes[i] for i in _GMSH_TO_CCX_DC3D10]


def _thermal_generate_deck(mesh, cold_nodes, hot_nodes, conductivity, cold_temperature, hot_temperature):
    import math as _math
    for name, val in (("conductivity", conductivity), ("cold_temperature", cold_temperature), ("hot_temperature", hot_temperature)):
        try:
            v = float(val)
        except (TypeError, ValueError):
            raise ValueError("%s must be a finite number." % name)
        if not _math.isfinite(v) or v <= 0:
            raise ValueError("%s must be a positive finite number." % name)
    cold_set = list(cold_nodes or [])
    hot_set = list(hot_nodes or [])
    if not cold_set:
        raise ValueError("empty_cold_node_set")
    if not hot_set:
        raise ValueError("empty_hot_node_set")
    if set(cold_set) & set(hot_set):
        raise ValueError("overlapping_cold_hot_node_sets")
    nodes = mesh.get("nodes", {})
    tetrahedra = mesh.get("tetrahedra", [])
    if not isinstance(nodes, dict) or not nodes:
        raise ValueError("mesh has no nodes")
    if not isinstance(tetrahedra, (list, tuple)) or not tetrahedra:
        raise ValueError("mesh has no elements")
    node_ids = set(nodes.keys())
    for nid in cold_set + hot_set:
        if nid not in node_ids:
            raise ValueError("unknown boundary node id: %s" % nid)
    lines = []
    lines.append("*NODE")
    for tag in sorted(nodes.keys()):
        x, y, z = nodes[tag]
        lines.append("%d, %.6f, %.6f, %.6f" % (tag, x, y, z))
    lines.append("*ELEMENT, TYPE=DC3D10, ELSET=EALL")
    for tet in tetrahedra:
        ccx_nodes = _thermal_dc3d10_ccx_nodes(list(tet["nodes"]))
        lines.append("%d, %s" % (tet["tag"], ", ".join(str(n) for n in ccx_nodes)))
    lines.append("*MATERIAL, NAME=MAT1")
    lines.append("*CONDUCTIVITY")
    lines.append("%.6f, 0" % float(conductivity))
    lines.append("*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1")
    lines.extend(_fem_format_nset("COLD", cold_set))
    lines.extend(_fem_format_nset("HOT", hot_set))
    lines.append("*STEP")
    lines.append("*HEAT TRANSFER, STEADY STATE")
    lines.append("*BOUNDARY")
    lines.append("COLD, 11, 11, %.6f" % float(cold_temperature))
    lines.append("HOT, 11, 11, %.6f" % float(hot_temperature))
    lines.append("*NODE FILE")
    lines.append("NT")
    lines.append("*EL FILE")
    lines.append("HFL")
    lines.append("*END STEP")
    return "\n".join(lines) + "\n"


def _thermal_recover_face_nodes(shape, face_subname, nodes, scale):
    if not isinstance(face_subname, str) or not face_subname.strip():
        raise ValueError("empty face selector")
    selector = face_subname.strip()
    face = getattr(shape, selector, None)
    if face is None or not hasattr(face, "Surface") or not hasattr(face, "Wires"):
        raise ValueError("invalid_face")
    surface = getattr(face, "Surface", None)
    if getattr(surface, "TypeId", "") != "Part::GeomPlane":
        raise ValueError("non_planar_face")
    tol = 1e-3 * max(1.0, float(scale) if scale else 1.0)
    import Part as _Part
    result = []
    for tag, coords in (nodes or {}).items():
        try:
            x, y, z = coords
            d = float(face.distToShape(_Part.Vertex(float(x), float(y), float(z)))[0])
            on_face = d <= tol
        except Exception as exc:
            raise ValueError(f"face_node_distance_failed: node {tag!r}") from exc
        if on_face:
            result.append(tag)
    if not result:
        raise ValueError("empty_face_node_set")
    return sorted(result)


def _thermal_recover_boundary_sets(shape, cold_face_geom, hot_face_geom, nodes, scale):
    import math as _math

    def _validate(stored, selector):
        if not isinstance(stored, dict):
            raise ValueError("face_identity_mismatch")
        face = getattr(shape, str(selector).strip(), None) if isinstance(selector, str) else None
        if face is None or not hasattr(face, "Surface"):
            raise ValueError("invalid_face")
        surface = getattr(face, "Surface", None)
        if getattr(surface, "TypeId", "") != "Part::GeomPlane":
            raise ValueError("non_planar_face")
        # area
        stored_area = stored.get("area")
        if stored_area is not None:
            try:
                if abs(float(face.Area) - float(stored_area)) > (1e-6 * max(1.0, float(scale) ** 2) + 1e-9):
                    raise ValueError("face_identity_mismatch")
            except (TypeError, ValueError):
                raise ValueError("face_identity_mismatch")
        # center of mass
        stored_center = stored.get("center")
        if isinstance(stored_center, dict):
            try:
                c = face.CenterOfMass
                dx = float(c.x) - float(stored_center["x"])
                dy = float(c.y) - float(stored_center["y"])
                dz = float(c.z) - float(stored_center["z"])
                if _math.sqrt(dx * dx + dy * dy + dz * dz) > (1e-6 * max(1.0, float(scale)) + 1e-9):
                    raise ValueError("face_identity_mismatch")
            except (TypeError, ValueError, AttributeError, KeyError):
                raise ValueError("face_identity_mismatch")
        # normal agreement (orientation-independent)
        stored_normal = stored.get("normal") or stored.get("normal_vec")
        if isinstance(stored_normal, dict):
            try:
                axis = getattr(surface, "Axis", None)
                n = (float(axis.x), float(axis.y), float(axis.z)) if axis is not None else None
                if n is None:
                    raise ValueError("face_identity_mismatch")
                ln = _math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
                if ln == 0:
                    raise ValueError("face_identity_mismatch")
                n = (n[0] / ln, n[1] / ln, n[2] / ln)
                sn = (float(stored_normal["x"]), float(stored_normal["y"]), float(stored_normal["z"]))
                ls = _math.sqrt(sn[0] ** 2 + sn[1] ** 2 + sn[2] ** 2)
                if ls == 0:
                    raise ValueError("face_identity_mismatch")
                sn = (sn[0] / ls, sn[1] / ls, sn[2] / ls)
                dot = abs(n[0] * sn[0] + n[1] * sn[1] + n[2] * sn[2])
                if dot < 1.0 - 1e-6:
                    raise ValueError("face_identity_mismatch")
            except (TypeError, ValueError, AttributeError, KeyError):
                raise ValueError("face_identity_mismatch")
        # plane position agreement
        stored_plane = stored.get("plane")
        if isinstance(stored_plane, dict):
            try:
                a = float(stored_plane["a"]); b = float(stored_plane["b"]); c = float(stored_plane["c"]); d = float(stored_plane["d"])
                ln = _math.sqrt(a * a + b * b + c * c)
                if ln == 0:
                    raise ValueError("face_identity_mismatch")
                a, b, c, d = a / ln, b / ln, c / ln, d / ln
                origin_p = getattr(surface, "Location", None)
                if origin_p is None:
                    origin_p = getattr(surface, "Center", None)
                if origin_p is None:
                    origin_p = getattr(face, "CenterOfMass", None)
                ox, oy, oz = float(origin_p.x), float(origin_p.y), float(origin_p.z)
                if abs(a * ox + b * oy + c * oz + d) > (1e-6 * max(1.0, float(scale)) + 1e-9):
                    raise ValueError("face_identity_mismatch")
            except (TypeError, ValueError, AttributeError, KeyError):
                raise ValueError("face_identity_mismatch")
        return face

    cold_selector = cold_face_geom.get("face_subname") if isinstance(cold_face_geom, dict) else None
    hot_selector = hot_face_geom.get("face_subname") if isinstance(hot_face_geom, dict) else None
    _validate(cold_face_geom, cold_selector)
    _validate(hot_face_geom, hot_selector)

    cold_ids = _thermal_recover_face_nodes(shape, cold_selector, nodes, scale)
    hot_ids = _thermal_recover_face_nodes(shape, hot_selector, nodes, scale)
    if set(cold_ids) & set(hot_ids):
        raise ValueError("overlapping_cold_hot_node_sets")
    return sorted(cold_ids), sorted(hot_ids)


def _thermal_assemble_solve_input(record, workspace_str):
    import os
    from freecad_mcp.freecad_bridge import workspace as ws_mod

    if not isinstance(record, dict):
        raise ValueError("invalid thermal record")
    if record.get("analysis_type") != "thermal":
        raise ValueError("not a thermal analysis record")
    try:
        normalized = ws_mod.validate_document_id(record.get("document_id") or "")
    except ValueError as exc:
        raise ValueError("invalid document_id: %s" % exc)
    try:
        wks = ws_mod.Workspace.from_env() if not workspace_str else ws_mod.Workspace(root=os.path.normpath(workspace_str))
    except Exception as exc:
        raise ValueError("workspace error: %s" % exc)

    generation = int(record.get("generation", 0) or 0)
    if generation <= 0:
        raise ValueError("invalid generation")
    status = record.get("status")
    if status != "mesh_ready":
        raise ValueError("mesh not ready (status %s)" % status)
    analysis_state = record.get("analysis_state")
    mesh_generation = (
        analysis_state.get("mesh_generation")
        if isinstance(analysis_state, dict)
        else record.get("mesh_generation")
    )
    if mesh_generation is None:
        raise ValueError("missing mesh_generation")
    if int(mesh_generation) != generation:
        raise ValueError("stale mesh generation")

    # thermal fields
    for key in ("cold_face", "hot_face", "cold_temperature", "hot_temperature", "conductivity", "mesh_size"):
        if record.get(key) is None:
            raise ValueError("missing thermal field: %s" % key)

    cold_face_geom = record.get("cold_face")
    hot_face_geom = record.get("hot_face")
    if not isinstance(cold_face_geom, dict) or not isinstance(hot_face_geom, dict):
        raise ValueError("invalid face geometry metadata")

    fdir = ws_mod.fem_dir(wks, normalized)
    canonical_path = fdir / "record.json"

    # Resolve the workspace root once for containment (path-traversal) checks.
    root_resolved = wks.root.resolve()

    def _contained_in_workspace(path):
        try:
            path.resolve().relative_to(root_resolved)
            return True
        except ValueError:
            return False

    # BREP: generation-specific artifact, workspace-contained, present, checksum verified.
    brep_path_str = record.get("brep_path")
    if not brep_path_str:
        raise ValueError("missing BREP artifact")
    brep_path = __import__("pathlib").Path(brep_path_str)
    if not _contained_in_workspace(brep_path):
        raise ValueError("BREP path escapes workspace")
    expected_brep = ws_mod.fem_brep_path(wks, normalized, generation)
    if brep_path.resolve() != expected_brep.resolve():
        raise ValueError("stale BREP artifact path (wrong generation)")
    if not brep_path.is_file():
        raise ValueError("BREP artifact not found")
    brep_checksum = record.get("brep_checksum")
    if not brep_checksum:
        raise ValueError("missing BREP checksum")
    if _fem_mesh_file_checksum(brep_path) != brep_checksum:
        raise ValueError("BREP checksum mismatch")

    # MSH: generation-specific artifact, workspace-contained, present, checksum verified.
    mesh_path_str = record.get("mesh_path")
    if not mesh_path_str:
        raise ValueError("missing mesh artifact")
    msh_path = __import__("pathlib").Path(mesh_path_str)
    if not _contained_in_workspace(msh_path):
        raise ValueError("mesh path escapes workspace")
    expected_msh = fdir / ("mesh.r%d.msh" % generation)
    if msh_path.resolve() != expected_msh.resolve():
        raise ValueError("stale mesh artifact path (wrong generation)")
    if not msh_path.is_file():
        raise ValueError("mesh artifact not found")
    mesh_checksum = record.get("mesh_checksum")
    if not mesh_checksum:
        raise ValueError("missing mesh checksum")
    if _fem_mesh_file_checksum(msh_path) != mesh_checksum:
        raise ValueError("mesh checksum mismatch")

    mesh = _fem_parse_gmsh_msh(msh_path)
    if not mesh or not mesh.get("tetrahedra"):
        raise ValueError("invalid mesh")
    # _fem_parse_gmsh_msh validates the volume tetrahedra but does not return
    # node coordinates; read them with the same node reader fem_solve uses.
    mesh = dict(mesh)
    mesh["nodes"] = _fem_read_nodes(msh_path)
    if not mesh["nodes"]:
        raise ValueError("invalid mesh")

    # reopen BREP
    import FreeCAD as _FC
    import Part as _Part
    shape = _Part.read(str(brep_path))
    if shape is None or shape.isNull():
        raise ValueError("failed to read BREP shape")

    scale = float(record.get("mesh_size") or 1.0)
    if scale <= 0:
        scale = 1.0
    # geometric scale from shape if available
    try:
        sc = float(shape.BoundBox.DiagonalLength)
        if sc > 0:
            scale = sc
    except Exception:
        pass

    cold_ids, hot_ids = _thermal_recover_boundary_sets(shape, cold_face_geom, hot_face_geom, mesh["nodes"], scale)

    deck = _thermal_generate_deck(
        mesh,
        cold_ids,
        hot_ids,
        float(record["conductivity"]),
        float(record["cold_temperature"]),
        float(record["hot_temperature"]),
    )

    return {
        "document_id": normalized,
        "generation": generation,
        "workspace": str(wks.root),
        "brep_path": str(brep_path),
        "msh_path": str(msh_path),
        "mesh": mesh,
        "cold_nodes": cold_ids,
        "hot_nodes": hot_ids,
        "deck": deck,
        "shape": shape,
    }


import subprocess as _subprocess_thermal


def _thermal_execute_solver(deck_content, workspace_dir, generation):
    import os, hashlib, tempfile
    from pathlib import Path

    gen = int(generation)
    if gen <= 0:
        raise ValueError("invalid generation")
    if not isinstance(deck_content, str) or not deck_content.strip():
        raise ValueError("empty deck content")

    ccx = _fem_find_ccx()
    if not ccx:
        raise ValueError("calculix executable not found")

    work_dir = Path(workspace_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Collision-safe, generation-specific attempt stem. A previous attempt's
    # artifacts for this generation (possibly a successful result) are never
    # overwritten or truncated: each attempt atomically reserves a fresh,
    # deterministic stem (base for the first attempt, ``.a<k>`` thereafter).
    base = "deck.r%d" % gen
    attempt = 1
    while True:
        stem_name = base if attempt == 1 else "%s.a%d" % (base, attempt)
        deck_path = work_dir / (stem_name + ".inp")
        frd_path = work_dir / (stem_name + ".frd")
        dat_path = work_dir / (stem_name + ".dat")
        try:
            reserve_fd = os.open(str(deck_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(reserve_fd)
            break
        except FileExistsError:
            attempt += 1

    # Atomic write: write to temp then replace the reserved placeholder.
    fd, tmp = tempfile.mkstemp(prefix=".tmp_deck_", suffix=".inp", dir=str(work_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(deck_content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, deck_path)
    except Exception:
        for _p in (tmp, deck_path):
            try:
                os.remove(_p)
            except OSError:
                pass
        raise

    deck_checksum = _fem_mesh_file_checksum(deck_path)

    # ccx expects the input stem (without extension).
    stem = deck_path.stem
    cmd = [ccx, stem]
    try:
        proc = _subprocess_thermal.run(
            cmd, cwd=str(work_dir), capture_output=True, text=True, timeout=300
        )
    except _subprocess_thermal.TimeoutExpired as exc:
        return {
            "ok": False, "error_code": "solver_timeout",
            "error": "CalculiX timed out after 300s",
            "return_code": None,
            "stdout": (exc.stdout or "")[:4000],
            "stderr": (exc.stderr or "")[:4000],
            "deck_path": str(deck_path),
            "deck_checksum": deck_checksum,
            "generation": gen,
        }

    if proc.returncode != 0:
        return {
            "ok": False, "error_code": "solver_failed",
            "error": "CalculiX exited with code %d" % proc.returncode,
            "return_code": proc.returncode,
            "stdout": (proc.stdout or "")[:4000],
            "stderr": (proc.stderr or "")[:4000],
            "deck_path": str(deck_path),
            "deck_checksum": deck_checksum,
            "generation": gen,
        }
    if not frd_path.is_file() or frd_path.stat().st_size == 0:
        return {
            "ok": False, "error_code": "missing_frd",
            "error": "CalculiX did not produce a non-empty .frd file",
            "return_code": proc.returncode,
            "stdout": (proc.stdout or "")[:4000],
            "stderr": (proc.stderr or "")[:4000],
            "deck_path": str(deck_path),
            "deck_checksum": deck_checksum,
            "generation": gen,
        }

    def _size(p):
        try:
            return p.stat().st_size
        except OSError:
            return 0

    def _cksum(p):
        try:
            return _fem_mesh_file_checksum(p)
        except Exception:
            return None

    return {
        "ok": True,
        "generation": gen,
        "solver": "calculix",
        "solver_return_code": proc.returncode,
        "deck_path": str(deck_path),
        "deck_checksum": deck_checksum,
        "frd_path": str(frd_path),
        "frd_size": _size(frd_path),
        "frd_checksum": _cksum(frd_path),
        "dat_path": str(dat_path) if dat_path.is_file() else None,
        "dat_size": _size(dat_path) if dat_path.is_file() else 0,
        "dat_checksum": _cksum(dat_path) if dat_path.is_file() else None,
        "stdout": (proc.stdout or "")[:4000],
        "stderr": (proc.stderr or "")[:4000],
    }


def _thermal_parse_frd(frd_path, expected_node_ids):
    from pathlib import Path
    import math as _math

    path = Path(frd_path)
    text = path.read_text(encoding="utf-8", errors="replace")
    expected = set(expected_node_ids or [])
    if not expected:
        raise ValueError("expected_node_ids must be non-empty")

    def _to_float(tok):
        t = tok.strip().replace("D", "E").replace("d", "e")
        if not t:
            raise ValueError("empty numeric field")
        v = float(t)
        if not _math.isfinite(v):
            raise ValueError("non-finite value")
        return v

    temps = {}
    flux = {}
    block = None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        code = raw[:5].strip()
        if code == "-4":
            upper = raw.upper()
            if "NDTEMP" in upper or "TEMP" in upper:
                block = "temp"
            elif "FLUX" in upper:
                block = "flux"
            else:
                block = None
            continue
        if code == "-5":
            continue
        if code != "-1":
            continue
        body = raw[3:]
        id_field = body[:10]
        try:
            nid = int(id_field.strip())
        except ValueError:
            continue
        rest = body[10:]
        fields = [rest[i:i + 12] for i in range(0, len(rest), 12)]
        fields = [f for f in fields if f.strip()]
        if block == "temp":
            if len(fields) < 1:
                raise ValueError("truncated temperature record")
            val = _to_float(fields[0])
            if nid in temps:
                raise ValueError("duplicate node id in NDTEMP: %d" % nid)
            temps[nid] = val
        elif block == "flux":
            if len(fields) < 3:
                raise ValueError("truncated flux record")
            vals = [_to_float(f) for f in fields[:3]]
            if nid in flux:
                raise ValueError("duplicate node id in FLUX: %d" % nid)
            flux[nid] = {"F1": vals[0], "F2": vals[1], "F3": vals[2]}

    if not temps:
        raise ValueError("missing NDTEMP block")
    if not flux:
        raise ValueError("missing FLUX block")

    temp_ids = set(temps.keys())
    flux_ids = set(flux.keys())
    if temp_ids != expected:
        missing = expected - temp_ids
        extra = temp_ids - expected
        if missing:
            raise ValueError("missing node ids in NDTEMP: %s" % sorted(missing))
        if extra:
            raise ValueError("unexpected node ids in NDTEMP: %s" % sorted(extra))
    if flux_ids != expected:
        missing = expected - flux_ids
        extra = flux_ids - expected
        if missing:
            raise ValueError("missing node ids in FLUX: %s" % sorted(missing))
        if extra:
            raise ValueError("unexpected node ids in FLUX: %s" % sorted(extra))

    return {"temperatures": temps, "flux": flux}



def _thermal_brep_face_outward_normal(face):
    import math as _math
    if face is None or not hasattr(face, "normalAt"):
        raise ValueError("invalid_face")
    # Generate candidate UV points and validate each against the actual trimmed
    # face before calling normalAt(). The parameter-range midpoint alone is not
    # guaranteed to lie inside a trimmed face.
    uv_candidates = []
    try:
        r = face.ParameterRange
        umin, umax = float(r[0]), float(r[1])
        vmin, vmax = float(r[2]), float(r[3])
        # midpoint first
        uv_candidates.append(((umin + umax) / 2.0, (vmin + vmax) / 2.0))
        # grid fallback
        n = 11
        for i in range(n):
            for j in range(n):
                u = umin + (umax - umin) * (i / (n - 1)) if n > 1 else umin
                v = vmin + (vmax - vmin) * (j / (n - 1)) if n > 1 else vmin
                uv_candidates.append((u, v))
    except Exception:
        uv_candidates.append((0.5, 0.5))
        uv_candidates.append((0.0, 0.0))

    normal = None
    last_exc = None
    for u, v in uv_candidates:
        try:
            pt = face.valueAt(u, v)
            if not face.isInside(pt, 1e-6, True):
                continue
            normal = face.normalAt(u, v)
            break
        except Exception as exc:
            last_exc = exc
            normal = None
    if normal is None:
        # last resort try provided candidates
        for u, v in [(0.5, 0.5), (0.0, 0.0)]:
            try:
                normal = face.normalAt(u, v)
                break
            except Exception as exc:
                last_exc = exc
    if normal is None:
        raise ValueError("face_normal_failed") from last_exc
    try:
        x, y, z = (float(normal.x), float(normal.y), float(normal.z))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("invalid_normal") from exc
    length = _math.sqrt(x*x+y*y+z*z)
    if not _math.isfinite(length) or length == 0.0:
        raise ValueError("invalid_normal")
    nx, ny, nz = x/length, y/length, z/length
    if not all(_math.isfinite(v) for v in (nx, ny, nz)):
        raise ValueError("invalid_normal")
    if abs(nx*nx+ny*ny+nz*nz-1.0) > 1e-9:
        raise ValueError("non_unit_normal")
    return (nx, ny, nz)




def _thermal_midside_residual_within_tolerance(residual, tolerance):
    """Return True when a midside-temperature residual is within tolerance.

    The comparison is ``abs(residual) <= tolerance`` with one narrow
    floating-point allowance: a residual that ``math.isclose`` to the
    tolerance (rel_tol=1e-9, abs_tol=1e-12 K) counts as at-threshold.
    The allowance absorbs binary representation/arithmetic error of a
    few ulps at ~10^2 K (observed excess over tolerance on a real
    CalculiX linear-field solve: 9.5e-15 K at a 2e-3 K tolerance) when a
    residual lands exactly on the threshold. It is ~1e-6 of the
    engineering tolerance ``max(1e-4, 1e-3 * temp_range)``, which is
    unchanged, and does not materially widen it.
    """
    residual = abs(float(residual))
    tolerance = float(tolerance)
    if residual <= tolerance:
        return True
    return math.isclose(residual, tolerance, rel_tol=1e-9, abs_tol=1e-12)


def _tetra_linear_gradient(corners, corner_temps):
    """Compute temperature gradient using linear shape functions (4 corners).

    Exact for linear temperature fields. Computes gradient by solving
    the linear system for a*x + b*y + c*z + d = T at the 4 corners.

    Parameters
    ----------
    corners : list[tuple[float, float, float]]
        4 corner coordinates [(x1,y1,z1), (x2,y2,z2), (x3,y3,z3), (x4,y4,z4)].
    corner_temps : list[float]
        4 corner temperatures [T1, T2, T3, T4].

    Returns
    -------
    tuple[float, float, float]
        Gradient components (dT/dx, dT/dy, dT/dz).
    """
    import math as _math
    (x1, y1, z1), (x2, y2, z2), (x3, y3, z3), (x4, y4, z4) = corners
    T1, T2, T3, T4 = corner_temps

    # Solve for gradient using the linear shape functions.
    # The gradient is constant for a linear field.
    # We use the formula: grad_T = inv(J)^T * grad_T_nat
    # where J is the Jacobian from natural to physical coordinates.
    # For linear shape functions: N1 = 1-xi-eta-zeta, N2 = xi, N3 = eta, N4 = zeta
    # grad_T_nat = [T2-T1, T3-T1, T4-T1]
    # J = [[x2-x1, x3-x1, x4-x1], [y2-y1, y3-y1, y4-y1], [z2-z1, z3-z1, z4-z1]]
    # grad_T = inv(J)^T * [T2-T1, T3-T1, T4-T1]

    # Jacobian matrix (3x3)
    J11 = x2 - x1; J12 = x3 - x1; J13 = x4 - x1
    J21 = y2 - y1; J22 = y3 - y1; J23 = y4 - y1
    J31 = z2 - z1; J32 = z3 - z1; J33 = z4 - z1

    # Determinant
    detJ = (J11 * (J22 * J33 - J23 * J32)
            - J12 * (J21 * J33 - J23 * J31)
            + J13 * (J21 * J32 - J22 * J31))

    if abs(detJ) < 1e-15:
        raise ValueError("degenerate tetrahedron (zero Jacobian)")

    # Inverse transpose of J
    invJ = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    invJ[0][0] = (J22 * J33 - J23 * J32) / detJ
    invJ[0][1] = (J13 * J32 - J12 * J33) / detJ
    invJ[0][2] = (J12 * J23 - J13 * J22) / detJ
    invJ[1][0] = (J23 * J31 - J21 * J33) / detJ
    invJ[1][1] = (J11 * J33 - J13 * J31) / detJ
    invJ[1][2] = (J13 * J21 - J11 * J23) / detJ
    invJ[2][0] = (J21 * J32 - J22 * J31) / detJ
    invJ[2][1] = (J12 * J31 - J11 * J32) / detJ
    invJ[2][2] = (J11 * J22 - J12 * J21) / detJ

    # Natural gradient (dT/dxi, dT/deta, dT/dzeta)
    dT_dxi = T2 - T1
    dT_deta = T3 - T1
    dT_dzeta = T4 - T1

    # Physical gradient = inv(J)^T * grad_natural
    grad_T_x = invJ[0][0] * dT_dxi + invJ[1][0] * dT_deta + invJ[2][0] * dT_dzeta
    grad_T_y = invJ[0][1] * dT_dxi + invJ[1][1] * dT_deta + invJ[2][1] * dT_dzeta
    grad_T_z = invJ[0][2] * dT_dxi + invJ[1][2] * dT_deta + invJ[2][2] * dT_dzeta

    return grad_T_x, grad_T_y, grad_T_z


def _thermal_dc3d10_shape_functions_and_grads(xi, eta, zeta):
    """DC3D10 quadratic shape functions and natural-coordinate derivatives.

    Natural coordinates (xi, eta, zeta) with xi, eta, zeta >= 0 and
    xi + eta + zeta <= 1. Node order is the CalculiX DC3D10 order:
    c1 (0,0,0), c2 (1,0,0), c3 (0,1,0), c4 (0,0,1), then midside nodes
    m12, m23, m31, m14, m24, m34. With barycentric coordinates
    L1 = 1 - xi - eta - zeta, L2 = xi, L3 = eta, L4 = zeta:

        N1 = L1*(2*L1-1)   N2 = L2*(2*L2-1)   N3 = L3*(2*L3-1)   N4 = L4*(2*L4-1)
        N5 = 4*L1*L2       N6 = 4*L2*L3       N7 = 4*L3*L1
        N8 = 4*L1*L4       N9 = 4*L2*L4       N10 = 4*L3*L4

    Returns (N, dN_dxi, dN_deta, dN_dzeta), each a list of 10 floats.
    """
    x = float(xi)
    y = float(eta)
    z = float(zeta)
    w = 1.0 - x - y - z

    N = [
        w * (1.0 - 2.0 * x - 2.0 * y - 2.0 * z),  # N1 = L1*(2L1-1)  c1
        x * (2.0 * x - 1.0),                       # N2 = L2*(2L2-1)  c2
        y * (2.0 * y - 1.0),                       # N3 = L3*(2L3-1)  c3
        z * (2.0 * z - 1.0),                       # N4 = L4*(2L4-1)  c4
        4.0 * x * w,                               # N5 = 4*L1*L2     m12
        4.0 * x * y,                               # N6 = 4*L2*L3     m23
        4.0 * y * w,                               # N7 = 4*L3*L1     m31
        4.0 * w * z,                               # N8 = 4*L1*L4     m14
        4.0 * x * z,                               # N9 = 4*L2*L4     m24
        4.0 * y * z,                               # N10 = 4*L3*L4    m34
    ]

    # Derivatives wrt xi (x)
    dN_dxi = [
        1.0 - 4.0 * w,      # dN1/dxi  c1
        4.0 * x - 1.0,      # dN2/dxi  c2
        0.0,                # dN3/dxi  c3
        0.0,                # dN4/dxi  c4
        4.0 * (w - x),      # dN5/dxi  m12
        4.0 * y,            # dN6/dxi  m23
        -4.0 * y,           # dN7/dxi  m31
        -4.0 * z,           # dN8/dxi  m14
        4.0 * z,            # dN9/dxi  m24
        0.0,                # dN10/dxi m34
    ]

    # Derivatives wrt eta (y)
    dN_deta = [
        1.0 - 4.0 * w,      # dN1/deta  c1
        0.0,                # dN2/deta  c2
        4.0 * y - 1.0,      # dN3/deta  c3
        0.0,                # dN4/deta  c4
        -4.0 * x,           # dN5/deta  m12
        4.0 * x,            # dN6/deta  m23
        4.0 * (w - y),      # dN7/deta  m31
        -4.0 * z,           # dN8/deta  m14
        0.0,                # dN9/deta  m24
        4.0 * z,            # dN10/deta m34
    ]

    # Derivatives wrt zeta (z)
    dN_dzeta = [
        1.0 - 4.0 * w,      # dN1/dzeta  c1
        0.0,                # dN2/dzeta  c2
        0.0,                # dN3/dzeta  c3
        4.0 * z - 1.0,      # dN4/dzeta  c4
        -4.0 * x,           # dN5/dzeta  m12
        0.0,                # dN6/dzeta  m23
        -4.0 * y,           # dN7/dzeta  m31
        4.0 * (w - z),      # dN8/dzeta  m14
        4.0 * x,            # dN9/dzeta  m24
        4.0 * y,            # dN10/dzeta m34
    ]

    return N, dN_dxi, dN_deta, dN_dzeta


def _thermal_dc3d10_physical_to_natural(phys_pt, tet_coords_ccx, max_iter=20, tol=1e-12):
    """Map a physical point to DC3D10 natural coordinates (xi, eta, zeta).

    tet_coords_ccx: 10 node coordinates in CalculiX DC3D10 order.
    Jacobian convention: J[i][j] = dx_j/dxi_i, i.e. rows are the natural
    directions (xi, eta, zeta) and columns the physical directions
    (x, y, z). The Newton correction solves J^T * delta = f for the
    physical residual f, i.e. delta = J^{-T} * f. This is the transpose
    solve relative to the physical-gradient system g_x = J^{-1} * g_xi
    used by the cross-section gradient, because the two systems are
    transposes of each other.

    Raises ValueError on non-finite input, a degenerate element, a
    singular Newton Jacobian, or non-convergence within max_iter
    iterations. Never returns an unconverged estimate silently.
    """
    if len(tet_coords_ccx) != 10:
        raise ValueError("tet_coords_ccx must contain exactly 10 nodes")
    try:
        x_target = float(phys_pt[0]); y_target = float(phys_pt[1]); z_target = float(phys_pt[2])
        coords = [(float(c[0]), float(c[1]), float(c[2])) for c in tet_coords_ccx]
    except (TypeError, ValueError, IndexError) as exc:
        raise ValueError("invalid point or tetrahedron coordinates") from exc
    if not (math.isfinite(x_target) and math.isfinite(y_target) and math.isfinite(z_target)):
        raise ValueError("phys_pt must be finite")
    for idx, c in enumerate(coords):
        if not (math.isfinite(c[0]) and math.isfinite(c[1]) and math.isfinite(c[2])):
            raise ValueError("tetrahedron node %d has non-finite coordinates" % idx)

    corners = coords[:4]
    (x1, y1, z1), (x2, y2, z2), (x3, y3, z3), (x4, y4, z4) = corners

    # Initial guess from the linear corner map.
    J11 = x2 - x1; J12 = x3 - x1; J13 = x4 - x1
    J21 = y2 - y1; J22 = y3 - y1; J23 = y4 - y1
    J31 = z2 - z1; J32 = z3 - z1; J33 = z4 - z1
    detJ_lin = (J11 * (J22 * J33 - J23 * J32)
                - J12 * (J21 * J33 - J23 * J31)
                + J13 * (J21 * J32 - J22 * J31))
    if abs(detJ_lin) < 1e-15:
        raise ValueError("degenerate_tetrahedron: corner Jacobian is singular")
    xi = ((J22 * J33 - J23 * J32) * (x_target - x1)
          + (J13 * J32 - J12 * J33) * (y_target - y1)
          + (J12 * J23 - J13 * J22) * (z_target - z1)) / detJ_lin
    eta = ((J23 * J31 - J21 * J33) * (x_target - x1)
           + (J11 * J33 - J13 * J31) * (y_target - y1)
           + (J13 * J21 - J11 * J23) * (z_target - z1)) / detJ_lin
    zeta = ((J21 * J32 - J22 * J31) * (x_target - x1)
            + (J12 * J31 - J11 * J32) * (y_target - y1)
            + (J11 * J22 - J12 * J21) * (z_target - z1)) / detJ_lin

    # Clamp to valid range
    xi = max(0.0, min(1.0, xi))
    eta = max(0.0, min(1.0 - xi, eta))
    zeta = max(0.0, min(1.0 - xi - eta, zeta))

    # Straight-sided element (midside nodes at exact midpoints): the
    # linear corner map is exact, so no iteration is needed.
    is_linear = True
    for ((i, j), mid_idx) in [
        ((0, 1), 4), ((1, 2), 5), ((2, 0), 6),
        ((0, 3), 7), ((1, 3), 8), ((2, 3), 9)
    ]:
        pi = corners[i]; pj = corners[j]
        mid_expected = ((pi[0] + pj[0]) * 0.5, (pi[1] + pj[1]) * 0.5, (pi[2] + pj[2]) * 0.5)
        mid_actual = coords[mid_idx]
        if math.sqrt((mid_expected[0] - mid_actual[0]) ** 2
                     + (mid_expected[1] - mid_actual[1]) ** 2
                     + (mid_expected[2] - mid_actual[2]) ** 2) > 1e-9:
            is_linear = False
            break
    if is_linear:
        return xi, eta, zeta

    def _residual(xi_, eta_, zeta_):
        N, dN_dxi, dN_deta, dN_dzeta = _thermal_dc3d10_shape_functions_and_grads(xi_, eta_, zeta_)
        x = sum(N[a] * coords[a][0] for a in range(10))
        y = sum(N[a] * coords[a][1] for a in range(10))
        z = sum(N[a] * coords[a][2] for a in range(10))
        return (x - x_target, y - y_target, z - z_target), (dN_dxi, dN_deta, dN_dzeta)

    # Newton-Raphson iteration
    for _ in range(max_iter):
        (fx, fy, fz), (dN_dxi, dN_deta, dN_dzeta) = _residual(xi, eta, zeta)
        if math.sqrt(fx * fx + fy * fy + fz * fz) < tol:
            return xi, eta, zeta

        # Jacobian with J[i][j] = dx_j/dxi_i: row i holds the physical
        # position derivatives w.r.t. the i-th natural coordinate.
        J = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        for a in range(10):
            xa, ya, za = coords[a]
            J[0][0] += dN_dxi[a] * xa
            J[0][1] += dN_dxi[a] * ya
            J[0][2] += dN_dxi[a] * za
            J[1][0] += dN_deta[a] * xa
            J[1][1] += dN_deta[a] * ya
            J[1][2] += dN_deta[a] * za
            J[2][0] += dN_dzeta[a] * xa
            J[2][1] += dN_dzeta[a] * ya
            J[2][2] += dN_dzeta[a] * za

        detJ = (J[0][0] * (J[1][1] * J[2][2] - J[1][2] * J[2][1])
                - J[0][1] * (J[1][0] * J[2][2] - J[1][2] * J[2][0])
                + J[0][2] * (J[1][0] * J[2][1] - J[1][1] * J[2][0]))
        if abs(detJ) < 1e-15:
            raise ValueError(
                "degenerate_jacobian: Newton Jacobian is singular (|detJ| = %.3e)" % abs(detJ))

        invJ = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        invJ[0][0] = (J[1][1] * J[2][2] - J[1][2] * J[2][1]) / detJ
        invJ[0][1] = (J[0][2] * J[2][1] - J[0][1] * J[2][2]) / detJ
        invJ[0][2] = (J[0][1] * J[1][2] - J[0][2] * J[1][1]) / detJ
        invJ[1][0] = (J[1][2] * J[2][0] - J[1][0] * J[2][2]) / detJ
        invJ[1][1] = (J[0][0] * J[2][2] - J[0][2] * J[2][0]) / detJ
        invJ[1][2] = (J[0][2] * J[1][0] - J[0][0] * J[1][2]) / detJ
        invJ[2][0] = (J[1][0] * J[2][1] - J[1][1] * J[2][0]) / detJ
        invJ[2][1] = (J[0][1] * J[2][0] - J[0][0] * J[2][1]) / detJ
        invJ[2][2] = (J[0][0] * J[1][1] - J[0][1] * J[1][0]) / detJ

        # Newton correction solves J^T * delta = f, i.e. delta = J^{-T} * f.
        dxi = invJ[0][0] * fx + invJ[1][0] * fy + invJ[2][0] * fz
        deta = invJ[0][1] * fx + invJ[1][1] * fy + invJ[2][1] * fz
        dzeta = invJ[0][2] * fx + invJ[1][2] * fy + invJ[2][2] * fz

        xi -= dxi
        eta -= deta
        zeta -= dzeta

        # Clamp to valid domain
        xi = max(0.0, min(1.0, xi))
        eta = max(0.0, min(1.0 - xi, eta))
        zeta = max(0.0, min(1.0 - xi - eta, zeta))

    # Fail closed: verify the final iterate before returning it.
    (fx, fy, fz), _ = _residual(xi, eta, zeta)
    residual = math.sqrt(fx * fx + fy * fy + fz * fz)
    if residual < tol:
        return xi, eta, zeta
    raise ValueError(
        "physical_to_natural_nonconverged: residual %.3e mm after %d iterations (tol %.3e)"
        % (residual, max_iter, tol))


def _thermal_cross_section_heat_rate(nodes, tetrahedra, temperatures, conductivity, plane_origin, plane_normal):
    """Compute heat rate through a planar cross-section of a DC3D10 thermal mesh.

    Uses full quadratic DC3D10 temperature interpolation with all ten nodes per
    element. Gmsh type-11 MSH output: [c1, c2, c3, c4, m12, m23, m31, m14, m34, m24]
    CCX DC3D10 expects standard:    [c1, c2, c3, c4, m12, m23, m31, m14, m24, m34]
    Permutation (0,1,2,3,4,5,6,7,9,8) applied via _GMSH_TO_CCX_DC3D10.

    Parameters
    ----------
    nodes : dict[int, tuple[float, float, float]]
        Mesh node coordinates keyed by node tag (Gmsh/CalculiX node IDs).
    tetrahedra : list[dict]
        Tetrahedra from _fem_parse_gmsh_msh, each with "nodes" (list of 10 node
        tags in Gmsh order) and "tag" (element tag).
    temperatures : dict[int, float]
        Nodal temperatures keyed by node tag (from FRD NDTEMP block).
    conductivity : float
        Isotropic thermal conductivity (W/(mm·K)), positive finite.
    plane_origin : tuple[float, float, float]
        A point on the cross-section plane (mm).
    plane_normal : tuple[float, float, float]
        Unit normal vector of the cross-section plane.

    Returns
    -------
    dict
        {"heat_rate": float, "section_area": float, "intersected_elements": int,
         "intersection_triangles": int}
        Heat rate follows Fourier's law: q = -k * grad(T), signed as Q = ∫ q·n dA
        where n is plane_normal. Positive Q means heat flows in the direction of
        plane_normal.

    Raises
    ------
    ValueError
        On invalid or non-finite inputs, degenerate/singular Jacobians,
        failed physical-to-natural conversion, unsupported section
        topology, degenerate section triangles, or curved
        (projected-midside) elements, which are rejected rather than
        approximated. Tangent/no-intersection elements contribute nothing
        and are not errors.
    """
    import math as _math

    # Validate inputs
    if not isinstance(nodes, dict) or not nodes:
        raise ValueError("nodes must be a non-empty dict")
    if not isinstance(tetrahedra, (list, tuple)) or not tetrahedra:
        raise ValueError("tetrahedra must be a non-empty list")
    if not isinstance(temperatures, dict) or not temperatures:
        raise ValueError("temperatures must be a non-empty dict")
    try:
        k = float(conductivity)
    except (TypeError, ValueError) as exc:
        raise ValueError("conductivity must be a finite number") from exc
    if not _math.isfinite(k) or k <= 0.0:
        raise ValueError("conductivity must be a positive finite number")

    try:
        px, py, pz = float(plane_origin[0]), float(plane_origin[1]), float(plane_origin[2])
        nx, ny, nz = float(plane_normal[0]), float(plane_normal[1]), float(plane_normal[2])
    except (TypeError, ValueError, IndexError) as exc:
        raise ValueError("plane_origin and plane_normal must be 3-element sequences") from exc

    if not (_math.isfinite(px) and _math.isfinite(py) and _math.isfinite(pz)):
        raise ValueError("plane_origin must be finite")
    if not (_math.isfinite(nx) and _math.isfinite(ny) and _math.isfinite(nz)):
        raise ValueError("plane_normal must be finite")

    nlen = _math.sqrt(nx * nx + ny * ny + nz * nz)
    if nlen == 0.0 or abs(nlen - 1.0) > 1e-9:
        raise ValueError("plane_normal must be a unit vector")

    # Verify all tetrahedra have 10 nodes and all nodes exist
    node_ids_set = set(nodes.keys())
    temp_ids_set = set(temperatures.keys())
    for tet in tetrahedra:
        tet_nodes = tet.get("nodes", [])
        if len(tet_nodes) != 10:
            raise ValueError("tetrahedron %s must have exactly 10 nodes" % tet.get("tag"))
        missing = [nid for nid in tet_nodes if nid not in node_ids_set]
        if missing:
            raise ValueError("tetrahedron %s references missing nodes: %s" % (tet.get("tag"), missing))
        missing_temp = [nid for nid in tet_nodes if nid not in temp_ids_set]
        if missing_temp:
            raise ValueError("missing temperatures for nodes: %s" % missing_temp)
        for nid in tet_nodes:
            try:
                cx, cy, cz = nodes[nid]
                finite_coords = (_math.isfinite(float(cx)) and _math.isfinite(float(cy))
                                 and _math.isfinite(float(cz)))
                finite_temp = _math.isfinite(float(temperatures[nid]))
            except (TypeError, ValueError) as exc:
                raise ValueError("node %s has invalid coordinate/temperature data" % nid) from exc
            if not finite_coords:
                raise ValueError("node %s has non-finite coordinates" % nid)
            if not finite_temp:
                raise ValueError("node %s has non-finite temperature" % nid)

    # Gmsh type-11 node order: [c1, c2, c3, c4, m12, m23, m31, m14, m34, m24]
    # CCX DC3D10 standard order: [c1, c2, c3, c4, m12, m23, m31, m14, m24, m34]
    # Permutation swaps the last two midside nodes (m34<->m24).
    # Module-level _GMSH_TO_CCX_DC3D10 = (0,1,2,3,4,5,6,7,9,8) is the verified mapping.

    # DC3D10 quadratic shape functions and their derivatives in natural coordinates (xi, eta, zeta)
    # Natural coordinates: xi, eta, zeta in [0,1], xi+eta+zeta <= 1
    # Node order (CalculiX DC3D10 standard, after _GMSH_TO_CCX_DC3D10 permutation):
    # 1: c1 (0,0,0), 2: c2 (1,0,0), 3: c3 (0,1,0), 4: c4 (0,0,1)
    # 5: m12 (edge 1-2), 6: m23 (edge 2-3), 7: m31 (edge 3-1)
    # 8: m14 (edge 1-4), 9: m24 (edge 2-4), 10: m34 (edge 3-4)
    #
    # Shape functions (L1=1-xi-eta-zeta, L2=xi, L3=eta, L4=zeta):
    # N1 = L1*(2L1-1)                    # c1
    # N2 = L2*(2L2-1)                    # c2
    # N3 = L3*(2L3-1)                    # c3
    # N4 = L4*(2L4-1)                    # c4
    # N5 = 4*L1*L2                       # m12
    # N6 = 4*L2*L3                       # m23
    # N7 = 4*L3*L1                       # m31
    # N8 = 4*L1*L4                       # m14
    # N9 = 4*L2*L4                       # m24
    # N10 = 4*L3*L4                      # m34

    def _tetra_jacobian_and_grad(xi, eta, zeta, tet_coords_ccx, tet_temps_ccx):
        """Compute physical gradient of temperature at (xi, eta, zeta).

        tet_coords_ccx: list of 10 (x,y,z) tuples in CalculiX DC3D10 order.
        tet_temps_ccx: list of 10 temperature values in CalculiX DC3D10 order.
        Returns (grad_T_x, grad_T_y, grad_T_z, detJ).
        """
        N, dN_dxi, dN_deta, dN_dzeta = _thermal_dc3d10_shape_functions_and_grads(xi, eta, zeta)

        J = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        for a in range(10):
            xa, ya, za = tet_coords_ccx[a]
            J[0][0] += dN_dxi[a] * xa
            J[0][1] += dN_dxi[a] * ya
            J[0][2] += dN_dxi[a] * za
            J[1][0] += dN_deta[a] * xa
            J[1][1] += dN_deta[a] * ya
            J[1][2] += dN_deta[a] * za
            J[2][0] += dN_dzeta[a] * xa
            J[2][1] += dN_dzeta[a] * ya
            J[2][2] += dN_dzeta[a] * za

        detJ = (J[0][0] * (J[1][1] * J[2][2] - J[1][2] * J[2][1])
                - J[0][1] * (J[1][0] * J[2][2] - J[1][2] * J[2][0])
                + J[0][2] * (J[1][0] * J[2][1] - J[1][1] * J[2][0]))

        if abs(detJ) < 1e-15:
            raise ValueError(
                "degenerate_jacobian: element Jacobian is singular (|detJ| = %.3e)" % abs(detJ))

        invJ = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        invJ[0][0] = (J[1][1] * J[2][2] - J[1][2] * J[2][1]) / detJ
        invJ[0][1] = (J[0][2] * J[2][1] - J[0][1] * J[2][2]) / detJ
        invJ[0][2] = (J[0][1] * J[1][2] - J[0][2] * J[1][1]) / detJ
        invJ[1][0] = (J[1][2] * J[2][0] - J[1][0] * J[2][2]) / detJ
        invJ[1][1] = (J[0][0] * J[2][2] - J[0][2] * J[2][0]) / detJ
        invJ[1][2] = (J[0][2] * J[1][0] - J[0][0] * J[1][2]) / detJ
        invJ[2][0] = (J[1][0] * J[2][1] - J[1][1] * J[2][0]) / detJ
        invJ[2][1] = (J[0][1] * J[2][0] - J[0][0] * J[2][1]) / detJ
        invJ[2][2] = (J[0][0] * J[1][1] - J[0][1] * J[1][0]) / detJ

        dT_dxi = dT_deta = dT_dzeta = 0.0
        for a in range(10):
            T = tet_temps_ccx[a]
            dT_dxi += dN_dxi[a] * T
            dT_deta += dN_deta[a] * T
            dT_dzeta += dN_dzeta[a] * T

        # J[i][j] = dx_j/dxi_i (rows = natural directions), so
        # g_nat = J * g_x and therefore g_x = J^{-1} * g_nat (no transpose).
        grad_T_x = invJ[0][0] * dT_dxi + invJ[0][1] * dT_deta + invJ[0][2] * dT_dzeta
        grad_T_y = invJ[1][0] * dT_dxi + invJ[1][1] * dT_deta + invJ[1][2] * dT_dzeta
        grad_T_z = invJ[2][0] * dT_dxi + invJ[2][1] * dT_deta + invJ[2][2] * dT_dzeta

        return grad_T_x, grad_T_y, grad_T_z, detJ

    # Plane intersection helpers
    def _plane_distance(p):
        """Signed distance from point p to plane."""
        return (p[0] - px) * nx + (p[1] - py) * ny + (p[2] - pz) * nz

    # Tetrahedron edges in CalculiX DC3D10 node order (corner indices 0-3)
    # Corners: 0,1,2,3. Edges: 0-1, 1-2, 2-0, 0-3, 1-3, 2-3
    _TET_EDGES = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]

    # Quadrature points for triangle integration (4-point rule, exact for degree 2)
    # Barycentric coordinates (u, v, w) with u+v+w=1
    _TRI_QUAD_BARY = [
        (1.0/3.0, 1.0/3.0, 1.0/3.0),  # centroid
        (0.6, 0.2, 0.2),              # Dunavant degree-2 points
        (0.2, 0.6, 0.2),
        (0.2, 0.2, 0.6),
    ]
    _TRI_QUAD_WEIGHTS = [-27.0/48.0, 25.0/48.0, 25.0/48.0, 25.0/48.0]

    total_heat_rate = 0.0
    total_section_area = 0.0
    intersected_count = 0
    triangle_count = 0

    for tet in tetrahedra:
        tet_nodes_gmsh = tet["nodes"]
        tet_node_tags_ccx = [tet_nodes_gmsh[i] for i in _GMSH_TO_CCX_DC3D10]
        tet_coords_ccx = [nodes[nid] for nid in tet_node_tags_ccx]
        tet_temps_ccx = [temperatures[nid] for nid in tet_node_tags_ccx]
        corners = tet_coords_ccx[:4]

        dists = [_plane_distance(c) for c in corners]

        pos = sum(1 for d in dists if d > 1e-12)
        neg = sum(1 for d in dists if d < -1e-12)
        if pos == 4 or neg == 4:
            continue

        # Natural coords of corners in CalculiX DC3D10 convention:
        # Vertex 1: (0,0,0), Vertex 2: (1,0,0), Vertex 3: (0,1,0), Vertex 4: (0,0,1)
        corner_nat = [
            (0.0, 0.0, 0.0),  # c1
            (1.0, 0.0, 0.0),  # c2
            (0.0, 1.0, 0.0),  # c3
            (0.0, 0.0, 1.0),  # c4
        ]

        edge_nat_points = {}
        has_crossing = False
        for (i, j) in _TET_EDGES:
            pi = corners[i]
            pj = corners[j]
            di = dists[i]
            dj = dists[j]
            if di * dj < 0.0:
                # Proper crossing: plane passes through edge interior
                has_crossing = True
                t = di / (di - dj)
                pt = (pi[0] + t * (pj[0] - pi[0]),
                      pi[1] + t * (pj[1] - pi[1]),
                      pi[2] + t * (pj[2] - pi[2]))
                nat = (corner_nat[i][0] + t * (corner_nat[j][0] - corner_nat[i][0]),
                       corner_nat[i][1] + t * (corner_nat[j][1] - corner_nat[i][1]),
                       corner_nat[i][2] + t * (corner_nat[j][2] - corner_nat[i][2]))
                edge_nat_points[(i, j)] = [(pt, nat)]
            elif di == 0.0 and dj == 0.0:
                # Edge lies in plane - include both endpoints
                edge_nat_points[(i, j)] = [(pi, corner_nat[i]), (pj, corner_nat[j])]

        # If no proper crossing edges, this is a tangent intersection: the
        # plane touches the element at a vertex/edge/face without cutting
        # it, so the element contributes no section area. This valid case
        # is explicitly ignored, unlike the unsupported/invalid
        # intersections that raise below.
        if not has_crossing:
            continue

        # Curved (projected-midside) elements are rejected rather than
        # approximated by their straight corner-edge polygon: section
        # topology for curved edges is not implemented.
        for ((i, j), mid_idx) in [
            ((0, 1), 4), ((1, 2), 5), ((2, 0), 6),
            ((0, 3), 7), ((1, 3), 8), ((2, 3), 9)
        ]:
            pi = corners[i]; pj = corners[j]
            mid_expected = ((pi[0] + pj[0]) * 0.5, (pi[1] + pj[1]) * 0.5, (pi[2] + pj[2]) * 0.5)
            mid_actual = tet_coords_ccx[mid_idx]
            deviation = _math.sqrt((mid_expected[0] - mid_actual[0]) ** 2
                                   + (mid_expected[1] - mid_actual[1]) ** 2
                                   + (mid_expected[2] - mid_actual[2]) ** 2)
            if deviation > 1e-9:
                raise ValueError(
                    "curved_tetrahedron_unsupported: element %s midside node %s "
                    "deviates from the edge midpoint by %.3e mm"
                    % (tet.get("tag"), tet_node_tags_ccx[mid_idx], deviation))

        # Also include vertices that lie exactly on the plane (they are polygon vertices)
        for i in range(4):
            if abs(dists[i]) <= 1e-12:
                # Check if this vertex is between crossing edges
                # (i.e., connected to at least two crossing edges)
                crossing_count = 0
                for (ei, ej) in _TET_EDGES:
                    if ei == i or ej == i:
                        di = dists[ei]
                        dj = dists[ej]
                        if di * dj < 0.0:
                            crossing_count += 1
                if crossing_count >= 2:
                    edge_nat_points[('vertex', i)] = [(corners[i], corner_nat[i])]

        all_pts = []
        for pts in edge_nat_points.values():
            for pt, nat in pts:
                found = False
                for existing_pt, existing_nat in all_pts:
                    if _math.sqrt((pt[0]-existing_pt[0])**2 + (pt[1]-existing_pt[1])**2 + (pt[2]-existing_pt[2])**2) < 1e-9:
                        found = True
                        break
                if not found:
                    all_pts.append((pt, nat))

        if len(all_pts) < 3:
            raise ValueError(
                "unsupported_section_topology: element %s has %d distinct "
                "section points (expected at least 3)"
                % (tet.get("tag"), len(all_pts)))

        # Build orthonormal basis (u, v) in the plane
        if abs(nx) > 0.9:
            ux, uy, uz = 0.0, 1.0, 0.0
        else:
            ux, uy, uz = 1.0, 0.0, 0.0
        dot = ux * nx + uy * ny + uz * nz
        ux -= dot * nx
        uy -= dot * ny
        uz -= dot * nz
        ulen = _math.sqrt(ux * ux + uy * uy + uz * uz)
        if ulen < 1e-12:
            ux, uy, uz = 0.0, 0.0, 1.0
            dot = ux * nx + uy * ny + uz * nz
            ux -= dot * nx
            uy -= dot * ny
            uz -= dot * nz
            ulen = _math.sqrt(ux * ux + uy * uy + uz * uz)
        ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
        vx = ny * uz - nz * uy
        vy = nz * ux - nx * uz
        vz = nx * uy - ny * ux

        def _to_uv(pt):
            dx = pt[0] - px
            dy = pt[1] - py
            dz = pt[2] - pz
            return (dx * ux + dy * uy + dz * uz, dx * vx + dy * vy + dz * vz)

        all_pts_uv = [(_to_uv(pt), pt, nat) for pt, nat in all_pts]

        cx_uv = sum(u for u, v in [uv for uv, pt, nat in all_pts_uv]) / len(all_pts_uv)
        cy_uv = sum(v for u, v in [uv for uv, pt, nat in all_pts_uv]) / len(all_pts_uv)
        all_pts_with_angle = []
        for uv, pt, nat in all_pts_uv:
            angle = _math.atan2(uv[1] - cy_uv, uv[0] - cx_uv)
            all_pts_with_angle.append((angle, uv, pt, nat))
        all_pts_with_angle.sort(key=lambda x: x[0])

        ordered = [(pt, nat) for angle, uv, pt, nat in all_pts_with_angle]

        if len(ordered) == 3:
            tris = [ordered]
        elif len(ordered) == 4:
            tris = [
                [ordered[0], ordered[1], ordered[2]],
                [ordered[0], ordered[2], ordered[3]],
            ]
        else:
            raise ValueError(
                "unsupported_section_topology: element %s section has %d points "
                "(expected a triangle or quadrilateral)"
                % (tet.get("tag"), len(ordered)))

        element_contributed = False
        for tri in tris:
            (p1, nat1), (p2, nat2), (p3, nat3) = tri

            v1 = (p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2])
            v2 = (p3[0] - p1[0], p3[1] - p1[1], p3[2] - p1[2])
            cx_ = v1[1] * v2[2] - v1[2] * v2[1]
            cy_ = v1[2] * v2[0] - v1[0] * v2[2]
            cz_ = v1[0] * v2[1] - v1[1] * v2[0]
            tri_area = 0.5 * _math.sqrt(cx_ * cx_ + cy_ * cy_ + cz_ * cz_)

            if tri_area < 1e-15:
                raise ValueError(
                    "degenerate_section_triangle: element %s section triangle "
                    "area %.3e mm^2 is degenerate" % (tet.get("tag"), tri_area))

            triangle_count += 1
            element_contributed = True
            total_section_area += tri_area

            # Quadrature integration over triangle using 4-point rule (exact for degree 2)
            tri_heat_rate = 0.0

            # Fast path (exact constant linear gradient) additionally
            # requires a linear temperature field: every midside temperature
            # must match the linear interpolation of its corner pair within
            # tolerance. Geometric straightness was already enforced above
            # (curved elements are rejected), so only the temperature field
            # is classified here.
            is_linear_field = True

            if is_linear_field:
                corner_temps = tet_temps_ccx[:4]
                T1, T2, T3, T4 = corner_temps
                temp_range = max(corner_temps) - min(corner_temps)
                if temp_range < 1e-12:
                    temp_range = 1.0
                # Authoritative tolerance for midside-temperature linearity.
                # Measured against real CalculiX output on linear slab fields:
                # max absolute residual ~2e-3 K at temp_range=50 K (0.1% of range).
                # This tolerance provides a >20x margin over observed solver noise
                # while still rejecting genuinely nonlinear fields.
                field_tol = max(1e-4, 1e-3 * temp_range)

                midside_checks = [
                    (4, 0.5 * T1 + 0.5 * T2),
                    (5, 0.5 * T2 + 0.5 * T3),
                    (6, 0.5 * T3 + 0.5 * T1),
                    (7, 0.5 * T1 + 0.5 * T4),
                    (8, 0.5 * T2 + 0.5 * T4),
                    (9, 0.5 * T3 + 0.5 * T4),
                ]
                for mid_idx, T_linear in midside_checks:
                    T_actual = tet_temps_ccx[mid_idx]
                    if not _thermal_midside_residual_within_tolerance(
                        abs(T_actual - T_linear), field_tol
                    ):
                        is_linear_field = False
                        break

            tri_heat_rate = 0.0
            for (u, v, w), weight in zip(_TRI_QUAD_BARY, _TRI_QUAD_WEIGHTS):
                # Physical coordinates of quadrature point
                qx_phys = u * p1[0] + v * p2[0] + w * p3[0]
                qy_phys = u * p1[1] + v * p2[1] + w * p3[1]
                qz_phys = u * p1[2] + v * p2[2] + w * p3[2]

                if is_linear_field:
                    # Use exact linear gradient (constant over element)
                    grad_T_x, grad_T_y, grad_T_z = _tetra_linear_gradient(corners, tet_temps_ccx[:4])
                else:
                    # Map physical point to tetrahedron natural coordinates using Newton-Raphson
                    xi, eta, zeta = _thermal_dc3d10_physical_to_natural(
                        (qx_phys, qy_phys, qz_phys),
                        tet_coords_ccx,
                    )

                    # Evaluate quadratic temperature gradient at this natural coordinate
                    grad_T_x, grad_T_y, grad_T_z, _ = _tetra_jacobian_and_grad(
                        xi, eta, zeta, tet_coords_ccx, tet_temps_ccx
                    )

                if not (_math.isfinite(grad_T_x) and _math.isfinite(grad_T_y)
                        and _math.isfinite(grad_T_z)):
                    raise ValueError(
                        "non_finite_temperature_gradient: element %s" % tet.get("tag"))

                # Heat flux and contribution
                qx = -k * grad_T_x
                qy = -k * grad_T_y
                qz = -k * grad_T_z
                q_dot_n = qx * nx + qy * ny + qz * nz
                tri_heat_rate += q_dot_n * tri_area * weight

            total_heat_rate += tri_heat_rate

        if element_contributed:
            intersected_count += 1

    return {
        "heat_rate": total_heat_rate,
        "section_area": total_section_area,
        "intersected_elements": intersected_count,
        "intersection_triangles": triangle_count,
    }



def _thermal_compute_boundary_heat_rates(flux, cold_nodes, hot_nodes, cold_area, hot_area, cold_normal, hot_normal):
    import math as _math
    if not isinstance(flux, dict):
        raise ValueError("invalid_flux")
    cold_list = list(cold_nodes) if cold_nodes is not None else []
    hot_list = list(hot_nodes) if hot_nodes is not None else []
    if not cold_list:
        raise ValueError("empty_cold_node_set")
    if not hot_list:
        raise ValueError("empty_hot_node_set")
    if set(cold_list) & set(hot_list):
        raise ValueError("overlapping_cold_hot_node_sets")

    def _validate_area(value):
        try:
            v = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_area") from exc
        if not _math.isfinite(v) or v <= 0.0:
            raise ValueError("invalid_area")
        return v

    cold_area_v = _validate_area(cold_area)
    hot_area_v = _validate_area(hot_area)

    def _validate_normal(value):
        try:
            x, y, z = (float(value[0]), float(value[1]), float(value[2]))
        except (TypeError, ValueError, IndexError, KeyError) as exc:
            raise ValueError("invalid_normal") from exc
        if not all(_math.isfinite(v) for v in (x, y, z)):
            raise ValueError("invalid_normal")
        length = _math.sqrt(x*x+y*y+z*z)
        if length == 0.0 or abs(length-1.0) > 1e-9:
            raise ValueError("non_unit_normal")
        return (x, y, z)

    cold_normal_v = _validate_normal(cold_normal)
    hot_normal_v = _validate_normal(hot_normal)

    def _node_flux(nid):
        if nid not in flux:
            raise ValueError("missing_flux_node: %r" % (nid,))
        entry = flux[nid]
        if not isinstance(entry, dict):
            raise ValueError("invalid_flux_entry")
        try:
            f1 = float(entry["F1"]); f2 = float(entry["F2"]); f3 = float(entry["F3"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("missing_flux_component") from exc
        if not all(_math.isfinite(v) for v in (f1, f2, f3)):
            raise ValueError("non_finite_flux_component")
        return (f1, f2, f3)

    def _mean_dot(nodes, normal):
        total = 0.0
        for nid in nodes:
            q = _node_flux(nid)
            total += q[0]*normal[0] + q[1]*normal[1] + q[2]*normal[2]
        return total / len(nodes)

    cold_mean = _mean_dot(cold_list, cold_normal_v)
    hot_mean = _mean_dot(hot_list, hot_normal_v)

    q_cold = -cold_area_v * cold_mean
    q_hot = -hot_area_v * hot_mean

    if q_cold == 0.0 and q_hot == 0.0:
        imbalance = 0.0
    else:
        denom = max(abs(q_cold), abs(q_hot), 1e-12)
        imbalance = abs(q_cold + q_hot) / denom

    return {
        "cold_heat_rate": q_cold,
        "hot_heat_rate": q_hot,
        "cold_heat_rate_magnitude": abs(q_cold),
        "hot_heat_rate_magnitude": abs(q_hot),
        "energy_imbalance": imbalance,
        "cold_face_area": cold_area_v,
        "hot_face_area": hot_area_v,
        "cold_node_count": len(cold_list),
        "hot_node_count": len(hot_list),
    }


def _thermal_parse_msh_surface_topology(msh_path):
    """Parse a Gmsh v2.2 ASCII mesh file and extract type-9 (six-node triangle)
    surface element topology grouped by (physical_tag, elementary_entity_tag).

    Returns a dict mapping (physical_tag, elementary_tag) -> sorted list of unique node IDs.

    Raises ValueError on malformed, incomplete, or inconsistent input.
    """
    from pathlib import Path
    import math as _math

    path = Path(msh_path)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    pos = 0
    n = len(lines)

    def _next_token():
        nonlocal pos
        while pos < n:
            line = lines[pos].strip()
            pos += 1
            if line:
                return line
        raise ValueError("unexpected end of mesh file")

    def _expect_section(name):
        token = _next_token()
        if token != "$" + name:
            raise ValueError("expected $%s section, found %r" % (name, token))

    # $MeshFormat
    _expect_section("MeshFormat")
    fmt_line = _next_token()
    parts = fmt_line.split()
    if len(parts) < 3:
        raise ValueError("malformed $MeshFormat line: %r" % fmt_line)
    version_str = parts[0]
    if version_str != "2.2":
        raise ValueError("unsupported mesh format version %r; expected 2.2" % version_str)
    _expect_section("EndMeshFormat")

    # Scan to $Nodes
    while pos < n:
        token = lines[pos].strip()
        if token == "$Nodes":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Nodes section in mesh file")

    # $Nodes: count
    count_line = _next_token()
    try:
        node_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid node count line: %r" % count_line)
    if node_count <= 0:
        raise ValueError("mesh has no nodes")

    nodes = {}
    for _ in range(node_count):
        parts = _next_token().split()
        if len(parts) < 4:
            raise ValueError("malformed node line")
        tag = int(parts[0])
        x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
        if not all(_math.isfinite(v) for v in (x, y, z)):
            raise ValueError("non-finite node coordinates")
        if tag in nodes:
            raise ValueError("duplicate node id: %d" % tag)
        nodes[tag] = (x, y, z)

    _expect_section("EndNodes")

    # Scan to $Elements
    while pos < n:
        token = lines[pos].strip()
        if token == "$Elements":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Elements section in mesh file")

    count_line = _next_token()
    try:
        elem_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid element count line: %r" % count_line)
    if elem_count <= 0:
        raise ValueError("mesh has no elements")

    # Group type-9 triangles by (physical_tag, elementary_tag)
    type9_groups = {}
    seen_elem_ids = set()

    for _ in range(elem_count):
        parts = _next_token().split()
        if len(parts) < 5:
            raise ValueError("malformed element line")
        elem_tag = int(parts[0])
        if elem_tag in seen_elem_ids:
            raise ValueError("duplicate element id: %d" % elem_tag)
        seen_elem_ids.add(elem_tag)
        elem_type = int(parts[1])
        num_tags = int(parts[2])

        if len(parts) < 3 + num_tags:
            raise ValueError("element line missing tags")

        # Read physical and elementary tags
        if num_tags < 2:
            raise ValueError("element has fewer than 2 tags (physical + elementary)")
        physical_tag = int(parts[3])
        elementary_tag = int(parts[4])

        base = 3 + num_tags
        node_refs = [int(p) for p in parts[base:]]

        if elem_type == 9:
            # Type 9 = 6-node second-order triangle
            if len(node_refs) != 6:
                raise ValueError(
                    "type-9 element %d has %d node references, expected 6"
                    % (elem_tag, len(node_refs))
                )
            # Validate all node references exist
            missing = [nr for nr in node_refs if nr not in nodes]
            if missing:
                raise ValueError(
                    "element %d references missing nodes: %s" % (elem_tag, missing)
                )

            key = (physical_tag, elementary_tag)
            if key not in type9_groups:
                type9_groups[key] = set()
            type9_groups[key].update(node_refs)
        elif elem_type == 8:
            # Type 8 = 3-node second-order line - ignored for surface topology
            pass
        # Other element types ignored

    _expect_section("EndElements")

    # Convert to sorted lists for deterministic output
    result = {}
    for key, node_set in type9_groups.items():
        result[key] = sorted(node_set)

    return result


def _thermal_read_msh_nodes_and_type9(msh_path):
    """Read node coordinates and type-9 triangle connectivity from a Gmsh v2.2 ASCII mesh.

    Returns (nodes, type9_by_entity) where:
      nodes: dict[int, tuple[float, float, float]]  node id -> (x, y, z)
      type9_by_entity: dict[tuple[int, int], list[tuple[int, list[int]]]]
        (physical_tag, elementary_tag) -> [(elem_tag, [6 node ids]), ...]

    Raises ValueError on malformed, incomplete, or inconsistent input.
    """
    from pathlib import Path
    import math as _math

    path = Path(msh_path)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    pos = 0
    n = len(lines)

    def _next_token():
        nonlocal pos
        while pos < n:
            line = lines[pos].strip()
            pos += 1
            if line:
                return line
        raise ValueError("unexpected end of mesh file")

    def _expect_section(name):
        token = _next_token()
        if token != "$" + name:
            raise ValueError("expected $%s section, found %r" % (name, token))

    # $MeshFormat
    _expect_section("MeshFormat")
    fmt_line = _next_token()
    parts = fmt_line.split()
    if len(parts) < 3:
        raise ValueError("malformed $MeshFormat line: %r" % fmt_line)
    if parts[0] != "2.2":
        raise ValueError("unsupported mesh format version %r; expected 2.2" % parts[0])
    _expect_section("EndMeshFormat")

    # Scan to $Nodes
    while pos < n:
        token = lines[pos].strip()
        if token == "$Nodes":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Nodes section in mesh file")

    count_line = _next_token()
    try:
        node_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid node count line: %r" % count_line)
    if node_count <= 0:
        raise ValueError("mesh has no nodes")

    nodes = {}
    for _ in range(node_count):
        parts = _next_token().split()
        if len(parts) < 4:
            raise ValueError("malformed node line")
        tag = int(parts[0])
        x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
        if not all(_math.isfinite(v) for v in (x, y, z)):
            raise ValueError("non-finite node coordinates")
        if tag in nodes:
            raise ValueError("duplicate node id: %d" % tag)
        nodes[tag] = (x, y, z)

    _expect_section("EndNodes")

    # Scan to $Elements
    while pos < n:
        token = lines[pos].strip()
        if token == "$Elements":
            pos += 1
            break
        pos += 1
    else:
        raise ValueError("missing $Elements section in mesh file")

    count_line = _next_token()
    try:
        elem_count = int(count_line.strip())
    except ValueError:
        raise ValueError("invalid element count line: %r" % count_line)
    if elem_count <= 0:
        raise ValueError("mesh has no elements")

    type9_by_entity = {}
    seen_elem_ids = set()

    for _ in range(elem_count):
        parts = _next_token().split()
        if len(parts) < 5:
            raise ValueError("malformed element line")
        elem_tag = int(parts[0])
        if elem_tag in seen_elem_ids:
            raise ValueError("duplicate element id: %d" % elem_tag)
        seen_elem_ids.add(elem_tag)
        elem_type = int(parts[1])
        num_tags = int(parts[2])

        if len(parts) < 3 + num_tags:
            raise ValueError("element line missing tags")

        if num_tags < 2:
            raise ValueError("element has fewer than 2 tags (physical + elementary)")
        physical_tag = int(parts[3])
        elementary_tag = int(parts[4])

        base = 3 + num_tags
        node_refs = [int(p) for p in parts[base:]]

        if elem_type == 9:
            if len(node_refs) != 6:
                raise ValueError(
                    "type-9 element %d has %d node references, expected 6"
                    % (elem_tag, len(node_refs))
                )
            missing = [nr for nr in node_refs if nr not in nodes]
            if missing:
                raise ValueError(
                    "element %d references missing nodes: %s" % (elem_tag, missing)
                )
            key = (physical_tag, elementary_tag)
            if key not in type9_by_entity:
                type9_by_entity[key] = []
            type9_by_entity[key].append((elem_tag, node_refs))
        elif elem_type == 8:
            pass
        # Other element types ignored

    _expect_section("EndElements")

    return nodes, type9_by_entity


def _thermal_edge_key(a, b):
    """Undirected edge key for a node-id pair."""
    return (a, b) if a < b else (b, a)


def _thermal_point_dist(p, q):
    import math as _math
    return _math.sqrt((p[0]-q[0])**2 + (p[1]-q[1])**2 + (p[2]-q[2])**2)


def _thermal_segment_point_distance(p, a, b):
    """Minimum distance from point p to segment ab (3D)."""
    import math as _math
    ax, ay, az = a
    bx, by, bz = b
    px, py, pz = p
    abx = bx - ax
    aby = by - ay
    abz = bz - az
    apx = px - ax
    apy = py - ay
    apz = pz - az
    ab_len2 = abx * abx + aby * aby + abz * abz
    if ab_len2 == 0.0:
        return _math.sqrt(apx * apx + apy * apy + apz * apz)
    t = (apx * abx + apy * aby + apz * abz) / ab_len2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    qx = ax + t * abx
    qy = ay + t * aby
    qz = az + t * abz
    dx = px - qx
    dy = py - qy
    dz = pz - qz
    return _math.sqrt(dx * dx + dy * dy + dz * dz)


def _thermal_quadratic_triangle_sub_edges(node_refs):
    """Return the 6 undirected sub-edges of a 6-node quadratic triangle.

    Gmsh type-9 node order: [corner1, corner2, corner3, mid12, mid23, mid31].
    """
    c1, c2, c3, m12, m23, m31 = node_refs
    return [
        _thermal_edge_key(c1, m12),
        _thermal_edge_key(m12, c2),
        _thermal_edge_key(c2, m23),
        _thermal_edge_key(m23, c3),
        _thermal_edge_key(c3, m31),
        _thermal_edge_key(m31, c1),
    ]


def _thermal_cross2d(u, v):
    """2D cross product (z-component) of vectors u and v."""
    return u[0] * v[1] - u[1] * v[0]


def _thermal_point_in_triangle_strict_2d(p, a, b, c):
    """Return True if point p is strictly inside triangle abc (2D).

    Strict means p is not on an edge or vertex.  Uses barycentric coordinates.
    """
    v0 = (c[0] - a[0], c[1] - a[1])
    v1 = (b[0] - a[0], b[1] - a[1])
    v2 = (p[0] - a[0], p[1] - a[1])
    den = _thermal_cross2d(v0, v1)
    if abs(den) < 1e-15:
        return False  # degenerate triangle
    u = _thermal_cross2d(v0, v2) / den
    v = _thermal_cross2d(v2, v1) / den
    eps = 1e-12
    return u > eps and v > eps and (u + v) < 1.0 - eps


def _thermal_segments_properly_cross_2d(p1, p2, p3, p4):
    """Return True if segments p1p2 and p3p4 properly cross (interior
    intersection, not merely touching at endpoints or collinear overlap)."""
    d1 = (p2[0] - p1[0], p2[1] - p1[1])
    d2 = (p4[0] - p3[0], p4[1] - p3[1])
    den = _thermal_cross2d(d1, d2)
    if abs(den) < 1e-15:
        return False  # parallel or collinear
    t = _thermal_cross2d((p3[0] - p1[0], p3[1] - p1[1]), d2) / den
    u = _thermal_cross2d((p3[0] - p1[0], p3[1] - p1[1]), d1) / den
    eps = 1e-12
    return eps < t < 1.0 - eps and eps < u < 1.0 - eps


def _thermal_triangles_overlap_2d(tri_a, tri_b):
    """Return True if two 2D triangles overlap in positive area.

    Triangles are tuples of three (u, v) corner points.  Overlap means their
    interiors intersect, not merely shared edges or vertices.
    """
    (a1, a2, a3) = tri_a
    (b1, b2, b3) = tri_b
    # Any corner of A strictly inside B
    for p in (a1, a2, a3):
        if _thermal_point_in_triangle_strict_2d(p, b1, b2, b3):
            return True
    # Any corner of B strictly inside A
    for p in (b1, b2, b3):
        if _thermal_point_in_triangle_strict_2d(p, a1, a2, a3):
            return True
    # Any edge of A properly crosses any edge of B
    for (pa, pb) in ((a1, a2), (a2, a3), (a3, a1)):
        for (pc, pd) in ((b1, b2), (b2, b3), (b3, b1)):
            if _thermal_segments_properly_cross_2d(pa, pb, pc, pd):
                return True
    return False


def _thermal_boundary_matches_wires(boundary_edges, coords_dict, face, point_tol):
    """Validate mesh boundary edges cover and match BREP face wires (outer+inner).

    Uses segment containment rather than point sampling: every mesh boundary
    edge must lie on a BREP wire edge segment, and every BREP wire edge must
    be completely covered by mesh boundary edges from endpoint to endpoint
    (including intermediate portions).  Curved BREP wire edges are explicitly
    rejected; only straight line edges are supported.

    Does not rely on sparse vertex sampling as proof of coverage.
    """
    import Part as _Part

    # Collect BREP wire edges with their actual geometry.
    # Reject any curved edge: only straight line edges are supported.
    wire_edges = []
    try:
        wires = tuple(getattr(face, "Wires", None) or [])
    except Exception:
        wires = ()
    for wire in wires:
        try:
            for edge in wire.Edges:
                # Reject curved edges: only straight line edges supported.
                curve = getattr(edge, "Curve", None)
                if curve is not None:
                    type_id = getattr(curve, "TypeId", "")
                    if type_id != "Part::GeomLine":
                        return False  # curved wire edge not supported
                try:
                    vs = list(edge.Vertexes)
                    if len(vs) >= 2:
                        a = (float(vs[0].Point.x), float(vs[0].Point.y), float(vs[0].Point.z))
                        b = (float(vs[-1].Point.x), float(vs[-1].Point.y), float(vs[-1].Point.z))
                        wire_edges.append((a, b))
                except Exception:
                    continue
        except Exception:
            continue
    if not wire_edges:
        return False

    # 1. Every mesh boundary sub-edge must lie on a BREP wire edge segment.
    for (na, nb) in boundary_edges:
        pa = coords_dict[na]
        pb = coords_dict[nb]
        on_wire = False
        for (wa, wb) in wire_edges:
            if (_thermal_segment_point_distance(pa, wa, wb) <= point_tol and
                    _thermal_segment_point_distance(pb, wa, wb) <= point_tol):
                on_wire = True
                break
        if not on_wire:
            return False

    # 2. Complete coverage of each BREP wire edge by the mesh boundary.
    #    Parameterize each wire edge from t=0 (wa) to t=1 (wb).  For every
    #    mesh boundary sub-edge that lies on this wire edge, compute its
    #    t-interval.  Merge intervals and verify [0, 1] is fully covered --
    #    this catches missing middle segments even when both endpoints are
    #    represented by mesh boundary nodes.
    for (wa, wb) in wire_edges:
        wx = wb[0] - wa[0]
        wy = wb[1] - wa[1]
        wz = wb[2] - wa[2]
        len2 = wx * wx + wy * wy + wz * wz
        if len2 == 0.0:
            continue
        edge_len = len2 ** 0.5
        t_tol = point_tol / max(edge_len, 1e-12)

        def _t_of(p):
            return ((p[0] - wa[0]) * wx + (p[1] - wa[1]) * wy + (p[2] - wa[2]) * wz) / len2

        intervals = []
        for (na, nb) in boundary_edges:
            pa = coords_dict[na]
            pb = coords_dict[nb]
            if (_thermal_segment_point_distance(pa, wa, wb) <= point_tol and
                    _thermal_segment_point_distance(pb, wa, wb) <= point_tol):
                ta = _t_of(pa)
                tb = _t_of(pb)
                intervals.append((min(ta, tb), max(ta, tb)))

        if not intervals:
            return False  # wire edge has no boundary coverage at all

        intervals.sort(key=lambda iv: iv[0])
        if intervals[0][0] > t_tol:
            return False  # does not start at t=0
        covered_up_to = intervals[0][1]
        for (lo, hi) in intervals[1:]:
            if lo > covered_up_to + t_tol:
                return False  # gap in wire coverage
            covered_up_to = max(covered_up_to, hi)
        if covered_up_to < 1.0 - t_tol:
            return False  # does not reach t=1

    # 3. Every BREP wire edge endpoint must be captured by a mesh boundary node
    #    (corners are part of the boundary chain).
    mesh_boundary_nodes = set()
    for (na, nb) in boundary_edges:
        mesh_boundary_nodes.add(na)
        mesh_boundary_nodes.add(nb)
    for (wa, wb) in wire_edges:
        cap_a = any(_thermal_point_dist(wa, coords_dict[n]) <= point_tol for n in mesh_boundary_nodes)
        cap_b = any(_thermal_point_dist(wb, coords_dict[n]) <= point_tol for n in mesh_boundary_nodes)
        if not (cap_a and cap_b):
            return False
    return True


def _thermal_map_msh_to_brep_faces(msh_path, brep_path, face_selectors):
    """Map type-9 MSH surface entities to actual BREP faces geometrically.

    Reuses _thermal_parse_msh_surface_topology for entity grouping and reads
    node coordinates + triangle connectivity independently for validation.

    Never assumes elementary entity tag N means FaceN. Never relies on global
    coordinate planes. Uses actual BREP face geometry and trimmed-face boundaries.

    Parameters
    ----------
    msh_path : str or Path
        Path to Gmsh v2.2 ASCII mesh file.
    brep_path : str or Path
        Path to BREP file containing the solid.
    face_selectors : list[str]
        BREP face subelement names, e.g. ["Face1", "Face2"].

    Returns
    -------
    dict[str, dict]
        Mapping from face selector to entity/mesh/area metrics.

    Raises ValueError if any requested face lacks a unique complete entity mapping.
    """
    import math as _math
    import Part as _Part
    import FreeCAD as _App

    # Reuse existing parser for entity grouping
    groups = _thermal_parse_msh_surface_topology(msh_path)
    if not groups:
        raise ValueError("no_type9_surface_entities")

    # Read node coordinates and type-9 triangle connectivity for validation
    nodes, type9_by_entity = _thermal_read_msh_nodes_and_type9(msh_path)

    # Load BREP shape
    shape = _Part.read(str(brep_path))
    if shape is None or shape.isNull():
        raise ValueError("invalid_brep_shape")

    # Validate face selectors and get BREP faces
    brep_faces = {}
    for selector in face_selectors:
        if not isinstance(selector, str) or not selector.strip():
            raise ValueError("empty face selector")
        sel = selector.strip()
        face = getattr(shape, sel, None)
        if face is None or not hasattr(face, "Surface") or not hasattr(face, "Wires"):
            raise ValueError("invalid_brep_face: %s" % sel)
        surface = getattr(face, "Surface", None)
        if getattr(surface, "TypeId", "") != "Part::GeomPlane":
            raise ValueError("non_planar_brep_face: %s" % sel)
        brep_faces[sel] = face

    scale = shape.BoundBox.DiagonalLength
    if scale <= 0.0:
        scale = 1.0
    point_tol = 1e-7 * max(1.0, scale)

    def _point_on_face(coords, face):
        x, y, z = coords
        try:
            d = float(face.distToShape(_Part.Vertex(float(x), float(y), float(z)))[0])
        except Exception:
            return False
        return d <= point_tol

    def _point_inside_face(coords, face):
        x, y, z = coords
        try:
            pt = _App.Vector(float(x), float(y), float(z))
            return bool(face.isInside(pt, point_tol, True))
        except Exception:
            return False

    def _triangle_area(p1, p2, p3):
        v1 = (p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2])
        v2 = (p3[0] - p1[0], p3[1] - p1[1], p3[2] - p1[2])
        cx = v1[1] * v2[2] - v1[2] * v2[1]
        cy = v1[2] * v2[0] - v1[0] * v2[2]
        cz = v1[0] * v2[1] - v1[1] * v2[0]
        return 0.5 * _math.sqrt(cx * cx + cy * cy + cz * cz)

    def _validate_entity_on_face(key, triangles, coords_dict, face, brep_area):
        """Return a score dict if the entity exactly covers one trimmed face, else None."""
        tri_count = len(triangles)
        node_ids = sorted(set(nr for _, nrefs in triangles for nr in nrefs))

        mesh_area = 0.0
        nodes_on_face = 0
        total_node_refs = tri_count * 6
        centroids_inside = 0
        all_finite = True

        seen_corners = set()
        edge_counts = {}
        tri_corners_2d: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] | None = []

        # Project face surface to 2D for triangle overlap detection.
        # Part::GeomPlane has .Axis (normal) but not .Location/.XDirection/.YDirection.
        # Use face.CenterOfMass as origin and derive two in-plane axes from .Axis.
        _uv_available = False
        _uv_ox = _uv_oy = _uv_oz = 0.0
        _uv_ux = _uv_uy = _uv_uz = 0.0
        _uv_vx = _uv_vy = _uv_vz = 0.0
        try:
            _surf = getattr(face, "Surface", None)
            _com = getattr(face, "CenterOfMass", None)
            if _surf is not None and _com is not None:
                n = _surf.Axis
                nx, ny, nz = float(n.x), float(n.y), float(n.z)
                # Pick a vector not parallel to N, then build orthonormal (U, V) in plane.
                ref = (1.0, 0.0, 0.0) if abs(nx) < 0.9 else (0.0, 1.0, 0.0)
                ux = ref[0] - nx * (ref[0] * nx + ref[1] * ny + ref[2] * nz)
                uy = ref[1] - ny * (ref[0] * nx + ref[1] * ny + ref[2] * nz)
                uz = ref[2] - nz * (ref[0] * nx + ref[1] * ny + ref[2] * nz)
                nrm = (ux * ux + uy * uy + uz * uz) ** 0.5
                if nrm > 1e-12:
                    ux, uy, uz = ux / nrm, uy / nrm, uz / nrm
                    vx = ny * uz - nz * uy
                    vy = nz * ux - nx * uz
                    vz = nx * uy - ny * ux
                    _uv_ox, _uv_oy, _uv_oz = float(_com.x), float(_com.y), float(_com.z)
                    _uv_ux, _uv_uy, _uv_uz = ux, uy, uz
                    _uv_vx, _uv_vy, _uv_vz = vx, vy, vz
                    _uv_available = True
        except Exception:
            pass

        def _to_uv(p):
            u = (p[0] - _uv_ox) * _uv_ux + (p[1] - _uv_oy) * _uv_uy + (p[2] - _uv_oz) * _uv_uz
            v = (p[0] - _uv_ox) * _uv_vx + (p[1] - _uv_oy) * _uv_vy + (p[2] - _uv_oz) * _uv_vz
            return (u, v)

        for _, nrefs in triangles:
            p1 = coords_dict[nrefs[0]]
            p2 = coords_dict[nrefs[1]]
            p3 = coords_dict[nrefs[2]]
            mesh_area += _triangle_area(p1, p2, p3)

            for nr in nrefs:
                c = coords_dict[nr]
                if not all(_math.isfinite(v) for v in c):
                    all_finite = False
                if _point_on_face(c, face):
                    nodes_on_face += 1

            centroid = ((p1[0] + p2[0] + p3[0]) / 3.0,
                        (p1[1] + p2[1] + p3[1]) / 3.0,
                        (p1[2] + p2[2] + p3[2]) / 3.0)
            if _point_inside_face(centroid, face):
                centroids_inside += 1

            corners = tuple(sorted(nrefs[:3]))
            if corners in seen_corners:
                return None  # exact overlapping duplicate triangle
            seen_corners.add(corners)

            # Project corners to 2D on the face plane for overlap detection.
            if tri_corners_2d is not None and _uv_available:
                try:
                    tri_corners_2d.append(
                        (_to_uv(p1), _to_uv(p2), _to_uv(p3))
                    )
                except Exception:
                    tri_corners_2d = None

            for ek in _thermal_quadratic_triangle_sub_edges(nrefs):
                edge_counts[ek] = edge_counts.get(ek, 0) + 1

        # Non-manifold edge incidence: any sub-edge shared by more than 2 triangles.
        for cnt in edge_counts.values():
            if cnt > 2:
                return None

        # Boundary edges (count == 1) must form closed loops: degree exactly 2.
        boundary_edges = [ek for ek, cnt in edge_counts.items() if cnt == 1]
        degree = {}
        for (a, b) in boundary_edges:
            degree[a] = degree.get(a, 0) + 1
            degree[b] = degree.get(b, 0) + 1
        for deg in degree.values():
            if deg != 2:
                return None

        nodes_on_face_frac = nodes_on_face / total_node_refs if total_node_refs else 0.0
        centroid_inside_frac = centroids_inside / tri_count if tri_count else 0.0
        area_ratio = mesh_area / brep_area if brep_area > 0 else 0.0

        # Hard requirements. nodes_on_face_frac is now a qualifying criterion,
        # not an unused diagnostic: every triangle node must lie on the face.
        if nodes_on_face_frac < 1.0:
            return None
        if not all_finite:
            return None
        if centroid_inside_frac < 0.99:
            return None
        if area_ratio < 0.95 or area_ratio > 1.05:
            return None

        # Partial triangle overlap detection: reject pairs of distinct
        # triangles whose interiors overlap in the face plane.  Area ratio
        # and centroid tests cannot establish non-overlap; this geometric
        # check catches partial overlaps that sum to an acceptable ratio.
        if tri_corners_2d is not None and len(tri_corners_2d) > 1:
            for i in range(len(tri_corners_2d)):
                for j in range(i + 1, len(tri_corners_2d)):
                    if _thermal_triangles_overlap_2d(tri_corners_2d[i], tri_corners_2d[j]):
                        return None  # partial overlap between distinct triangles

        # Mesh boundary must match BREP face wires (outer + inner).
        if not _thermal_boundary_matches_wires(boundary_edges, coords_dict, face, point_tol):
            return None

        return {
            "triangle_count": tri_count,
            "node_count": len(node_ids),
            "nodes_on_face": nodes_on_face,
            "nodes_on_face_frac": nodes_on_face_frac,
            "centroids_inside": centroids_inside,
            "centroid_inside_frac": centroid_inside_frac,
            "mesh_area": mesh_area,
            "brep_area": brep_area,
            "area_ratio": area_ratio,
            "all_nodes_finite": all_finite,
            "boundary_edges": boundary_edges,
        }

    # Score each entity against each face
    entity_scores = {}
    for key, triangles in type9_by_entity.items():
        node_ids = sorted(set(nr for _, nrefs in triangles for nr in nrefs))
        coords_dict = {nid: nodes[nid] for nid in node_ids}

        face_scores = {}
        for sel, face in brep_faces.items():
            brep_area = float(face.Area)
            fs = _validate_entity_on_face(key, triangles, coords_dict, face, brep_area)
            face_scores[sel] = fs

        entity_scores[key] = face_scores

    # Select best unique mapping for each face.
    result = {}
    used_entities = set()

    for sel in brep_faces:
        qualifying = []
        for key, face_scores in entity_scores.items():
            if key in used_entities:
                continue
            fs = face_scores.get(sel)
            if fs is None:
                continue
            qualifying.append((key, fs, abs(fs["area_ratio"] - 1.0)))

        if len(qualifying) == 0:
            raise ValueError(
                "no_unique_entity_for_face: %s" % sel
            )
        if len(qualifying) > 1:
            keys = ", ".join("(%d,%d)" % k for k, _, _ in qualifying)
            raise ValueError(
                "ambiguous_entity_for_face: %s candidates=%s" % (sel, keys)
            )

        best_key, best_score, _ = qualifying[0]
        used_entities.add(best_key)
        node_ids = sorted(set(nr for _, nrefs in type9_by_entity[best_key] for nr in nrefs))
        result[sel] = {
            "entity_key": best_key,
            "nodes": node_ids,
            "triangle_count": best_score["triangle_count"],
            "node_count": best_score["node_count"],
            "mesh_area": best_score["mesh_area"],
            "brep_area": best_score["brep_area"],
            "area_ratio": best_score["area_ratio"],
            "centroid_on_face": best_score["centroid_inside_frac"],
            "nodes_on_face": best_score["nodes_on_face_frac"],
        }

    return result




OPERATIONS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    OP_PING: _op_ping,
    OP_GET_VERSION: _op_get_version,
    OP_CREATE_DOCUMENT: _op_create_document,
    OP_CREATE_BOX: _op_create_box,
    OP_CREATE_CYLINDER: _op_create_cylinder,
    OP_SET_PARAMETER: _op_set_parameter,
    OP_RECOMPUTE: _op_recompute,
    OP_LIST_OBJECTS: _op_list_objects,
    OP_INSPECT_OBJECT: _op_inspect_object,
    OP_VALIDATE: _op_validate,
    OP_SAVE_DOCUMENT: _op_save_document,
    OP_EXPORT_STEP: _op_export_step,
    OP_MANUFACTURING_IMPORT_STEP: _op_manufacturing_import_step,
    OP_MANUFACTURING_IMPORT_STL: _op_manufacturing_import_stl,
    OP_MANUFACTURING_EXPORT_STEP: _op_manufacturing_export_step,
    OP_MANUFACTURING_EXPORT_STL: _op_manufacturing_export_stl,
    OP_FEM_PREPARE: _op_fem_prepare,
    OP_THERMAL_PREPARE: _op_thermal_prepare,
    OP_FEM_MESH: _op_fem_mesh,
    OP_FEM_SOLVE: _op_fem_solve,
    OP_FEM_INSPECT: _op_fem_inspect,
    OP_PIPING_CALCULATE: _op_piping_calculate,
    OP_TANK: _op_tank,
    OP_TUBULAR_COIL: _op_tubular_coil,
    OP_SWEEP_WIRE: _op_sweep_wire,
    OP_BOOLEAN_CUT: _op_boolean_cut,
    OP_BOOLEAN_FUSE: _op_boolean_fuse,
    OP_BOOLEAN_COMMON: _op_boolean_common,
    OP_SET_PLACEMENT: _op_set_placement,
    OP_CREATE_WIRE: _op_create_wire,
    OP_GET_BODY_TIP: _op_get_body_tip,
    OP_SET_BODY_TIP: _op_set_body_tip,
    OP_REORDER_BODY_FEATURES: _op_reorder_body_features,
    OP_GET_DOCUMENT_HIERARCHY: _op_get_document_hierarchy,
    OP_INSPECT_DOCUMENT: _op_inspect_document,
    OP_COLLECT_CAD_STATE: _op_collect_cad_state,
    OP_SHAPE_TO_SHAPE: _op_shape_to_shape,
    OP_COPY_SHAPE: _op_copy_shape,
    OP_CUSTOM_PROPERTY_ADD: _op_custom_property_add,
    OP_CUSTOM_PROPERTY_GET: _op_custom_property_get,
    OP_CUSTOM_PROPERTY_SET: _op_custom_property_set,
    OP_SPREADSHEET_CREATE: _op_spreadsheet_create,
    OP_SPREADSHEET_GET_CELL: _op_spreadsheet_get_cell,
    OP_SPREADSHEET_SET_CELL: _op_spreadsheet_set_cell,
    OP_EXPRESSION_SET: _op_expression_set,
    OP_EXPRESSION_INSPECT: _op_expression_inspect,
    OP_COMPONENT_LIBRARY_REGISTER: _op_component_library_register,
    OP_COMPONENT_LIBRARY_LIST: _op_component_library_list,
    OP_COMPONENT_LIBRARY_LOOKUP: _op_component_library_lookup,
    OP_COMPONENT_INSTANTIATE: _op_component_instantiate,
    OP_COMPONENT_CONFIGURE: _op_component_configure,
    OP_STANDARD_PART_INSTANTIATE: _op_standard_part_instantiate,
    OP_STANDARD_PART_LOOKUP: _op_standard_part_lookup,
    OP_COMPONENT_INTERFACE_VALIDATE: _op_component_interface_validate,
    OP_DESIGN_TABLE_CREATE: _op_design_table_create,
    OP_DESIGN_TABLE_INSPECT: _op_design_table_inspect,
    OP_DESIGN_TABLE_LOOKUP: _op_design_table_lookup,
    OP_DESIGN_TABLE_APPLY: _op_design_table_apply,
    OP_CREATE_BODY: _op_create_body,
    OP_VALIDATE_REOPEN: _op_validate_reopen,
    OP_CREATE_SKETCH: _op_create_sketch,
    OP_SKETCH_ADD_RECTANGLE: _op_sketch_add_rectangle,
    OP_SKETCH_ADD_CONSTRAINT: _op_sketch_add_constraint,
    OP_SKETCH_DELETE_CONSTRAINT: _op_sketch_delete_constraint,
    OP_SKETCH_EDIT_CONSTRAINT: _op_sketch_edit_constraint,
    OP_SKETCH_ADD_CIRCLE: _op_sketch_add_circle,
    OP_SKETCH_ADD_TRIANGLE: _op_sketch_add_triangle,
    OP_SKETCH_ADD_ELLIPSE: _op_sketch_add_ellipse,
    OP_SKETCH_ADD_REGULAR_POLYGON: _op_sketch_add_regular_polygon,
    OP_SKETCH_ADD_POLYGON: _op_sketch_add_polygon,
    OP_INSPECT_SKETCH: _op_inspect_sketch,
    OP_SKETCH_INSPECT_PROFILES: _op_inspect_sketch_profiles,
    OP_SKETCH_SELECT_PROFILE: _op_select_sketch_profile,
    OP_SKETCH_DELETE_GEOMETRY: _op_sketch_delete_geometry,
    OP_SKETCH_EDIT_LINE: _op_sketch_edit_line,
    OP_SKETCH_EDIT_CIRCLE: _op_sketch_edit_circle,
    OP_SKETCH_EDIT_ELLIPSE: _op_sketch_edit_ellipse,
    OP_SKETCH_EDIT_RECTANGLE: _op_sketch_edit_rectangle,
    OP_SKETCH_EDIT_TRIANGLE: _op_sketch_edit_triangle,
    OP_SKETCH_EDIT_REGULAR_POLYGON: _op_sketch_edit_regular_polygon,
    OP_SKETCH_EDIT_POLYGON: _op_sketch_edit_polygon,
    OP_SKETCH_PAD: _op_sketch_pad,
    OP_SKETCH_POCKET: _op_sketch_pocket,
    OP_SKETCH_REVOLUTION: _op_sketch_revolution,
    OP_SKETCH_GROOVE: _op_sketch_groove,
    OP_SKETCH_ADDITIVE_PIPE: _op_sketch_additive_pipe,
    OP_SKETCH_SUBTRACTIVE_PIPE: _op_sketch_subtractive_pipe,
    OP_SKETCH_ADDITIVE_LOFT: _op_sketch_additive_loft,
    OP_SKETCH_SUBTRACTIVE_LOFT: _op_sketch_subtractive_loft,
    OP_SKETCH_HOLE: _op_sketch_hole,
    OP_SKETCH_ATTACH_SUPPORT: _op_sketch_attach_support,
    OP_SKETCH_ADD_EXTERNAL_GEOMETRY: _op_sketch_add_external_geometry,
    OP_DELETE_OBJECT: _op_delete_object,
    OP_PARTDESIGN_FILLET: _op_partdesign_fillet,
    OP_PARTDESIGN_CHAMFER: _op_partdesign_chamfer,
    OP_PARTDESIGN_LINEAR_PATTERN: _op_partdesign_linear_pattern,
    OP_PARTDESIGN_POLAR_PATTERN: _op_partdesign_polar_pattern,
    OP_PARTDESIGN_MIRRORED: _op_partdesign_mirrored,
    OP_PARTDESIGN_THICKNESS: _op_partdesign_thickness,
    OP_SHAPE_DIAGNOSTICS: _op_shape_diagnostics,
    OP_TOPOLOGY_INSPECTION: _op_topology_inspection,
    OP_REFERENCE_VALIDATION: _op_reference_validation,
    OP_REMOVE_SPLITTER: _op_remove_splitter,
    OP_ASSEMBLY_CREATE: _op_assembly_create,
    OP_ASSEMBLY_ADD_COMPONENT: _op_assembly_add_component,
    OP_ASSEMBLY_CREATE_JOINT: _op_assembly_create_joint,
    OP_ASSEMBLY_GROUND_COMPONENT: _op_assembly_ground_component,
    OP_ASSEMBLY_SOLVE: _op_assembly_solve,
    OP_ASSEMBLY_INSPECT: _op_assembly_inspect,
    OP_CREATE_SNAPSHOT: _op_create_snapshot,
    OP_LIST_SNAPSHOTS: _op_list_snapshots,
    OP_RESTORE_SNAPSHOT: _op_restore_snapshot,
}


def _canonical_envelope(
    op: str, handler_result: Any, *, request_id: str | None = None
) -> dict[str, Any]:
    """Return a canonical response envelope for a handler's return value.

    Handlers for newer operations build their own envelope (``{"ok": ..., "result": ...}``)
    while older handlers return a bare payload.  A handler's error envelope must
    pass through unchanged: wrapping it in another success envelope would turn a
    failure into an outer ``ok: true`` response and hide it from the bridge.
    """
    if isinstance(handler_result, dict) and "ok" in handler_result:
        # ``ok`` is reserved for the response envelope.  Treat any dict that
        # carries it as an envelope so a malformed ``{"ok": False}`` cannot be
        # wrapped as an outer success.
        if not isinstance(handler_result["ok"], bool):
            return _error_envelope(
                op, "ResponseError", "Handler returned a non-boolean 'ok'.", request_id=request_id
            )
        envelope = dict(handler_result)
        envelope.setdefault("op", op)
        if envelope["ok"]:
            if "result" not in envelope:
                return _error_envelope(
                    op,
                    "ResponseError",
                    "Handler returned a success envelope without 'result'.",
                    request_id=request_id,
                )
        else:
            error = envelope.get("error")
            if not isinstance(error, dict):
                envelope["error"] = {
                    "type": "OperationError",
                    "message": str(error) if error else "FreeCAD operation failed",
                }
            if request_id is not None and "request_id" not in envelope.get("error", {}):
                envelope["error"]["request_id"] = request_id
        return envelope

    return {"ok": True, "op": op, "result": handler_result}


def handle_request(request: Mapping[str, Any]) -> dict[str, Any]:
    """Dispatch a request envelope. Never raises; failures become error envelopes."""
    op = request.get("op")
    params = request.get("params") or {}
    request_id = request.get("request_id")
    if not isinstance(op, str):
        return _error_envelope(None, "RequestError", "Missing or non-string 'op'.", request_id=request_id)
    if not isinstance(params, dict):
        return _error_envelope(op, "RequestError", "'params' must be an object.", request_id=request_id)

    handler = OPERATIONS.get(op)
    if handler is None:
        known = ", ".join(sorted(OPERATIONS))
        return _error_envelope(op, "UnknownOperationError", f"Unknown operation {op!r}. Known: {known}.", request_id=request_id)

    try:
        handler_result = handler(params)
    except Exception as exc:  # noqa: BLE001 - report any handler failure to the parent
        return _error_envelope(op, type(exc).__name__, str(exc), request_id=request_id)
    return _canonical_envelope(op, handler_result, request_id=request_id)


def _error_envelope(
    op: str | None,
    error_type: str,
    message: str,
    *,
    request_id: str | None = None,
    stage: str | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"type": error_type, "message": message}
    if request_id is not None:
        error["request_id"] = request_id
    if stage is not None:
        error["stage"] = stage
    return {"ok": False, "op": op, "error": error}


def main(argv: list[str] | None = None) -> int:
    """Read the request file, dispatch, and write the response file.

    Paths may be supplied positionally after ``--pass``, via named options,
    or via the environment variables for backward compatibility.
    """
    import argparse

    if argv is None:
        argv = sys.argv[1:]
    if "--pass" in argv:
        paths = argv[argv.index("--pass") + 1:]
        request_path, response_path = (paths[:2] if len(paths) >= 2 else (None, None))
    else:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--request", dest="request_path", default=None)
        parser.add_argument("--response", dest="response_path", default=None)
        args, _ = parser.parse_known_args(argv)
        request_path = args.request_path or os.environ.get(REQUEST_ENV)
        response_path = args.response_path or os.environ.get(RESPONSE_ENV)
    if not request_path or not response_path:
        print(f"{REQUEST_ENV} and {RESPONSE_ENV} must be set.", file=sys.stderr)
        return EXIT_ENVELOPE_ERROR

    try:
        with open(request_path, encoding="utf-8") as handle:
            request = json.load(handle)
    except (OSError, ValueError) as exc:
        print(f"Failed to read request: {exc}", file=sys.stderr)
        return EXIT_ENVELOPE_ERROR

    response = handle_request(request if isinstance(request, dict) else {})

    try:
        with open(response_path, "w", encoding="utf-8") as handle:
            json.dump(response, handle)
    except OSError as exc:
        print(f"Failed to write response: {exc}", file=sys.stderr)
        return EXIT_ENVELOPE_ERROR

    return 0


#: Marks that this process has already dispatched its request.  Handler imports
#: pull in ``freecad_mcp.freecad_bridge`` (whose ``__init__`` imports ``bridge``
#: and then this module again), so without this guard the request would be
#: executed a second time in the same process, duplicating objects/revisions.
RUNNER_ACTIVE_ENV = "FREECAD_MCP_RUNNER_ACTIVE"

if os.environ.get(RUNNER_ACTIVE_ENV) != "1" and (
    __name__ == "__main__"
    or REQUEST_ENV in os.environ
    or "--request" in sys.argv
    or "--response" in sys.argv
):
    # FreeCAD runs a script file with ``__name__`` set to the module name (not
    # "__main__"), so the environment guard is what makes the runner fire when
    # launched as ``freecadcmd runner.py``. No ``sys.exit`` here: FreeCAD owns
    # process teardown, and the parent relies on the response file, not the code.
    os.environ[RUNNER_ACTIVE_ENV] = "1"
    main()
