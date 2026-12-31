"""Direct operations delegated to an injected FreeCAD execution adapter."""

from __future__ import annotations

import math
from typing import Any

from freecad_mcp.freecad_bridge import FreeCadOperationError
from freecad_mcp.freecad_bridge.errors import resolve_error_code
from freecad_mcp.freecad_bridge.runner import MAX_POLYGON_SIDES

from .contracts import BackendStatus, BuildRequest, BuildResult

_BOX_PROPS = {"Length", "Width", "Height"}
_CYLINDER_PROPS = {"Radius", "Height"}


def validate_direct_request(op: str, params: Any) -> None:
    """Apply the direct tools' validation before invoking an executor."""
    if op in ("create_box", "tank"):
        if any(params.get(key, default) <= 0 for key, default in zip(
            ("length", "width", "height"), (10, 5, 3) if op == "create_box" else (20, 15, 10)
        )):
            raise ValueError("length, width, height must be positive")
    elif op == "create_cylinder":
        if params.get("radius", 2) <= 0 or params.get("height", 7) <= 0:
            raise ValueError("radius and height must be positive")
    elif op == "set_parameter":
        if "property" in params:
            prop = params["property"].strip()
            if prop not in _BOX_PROPS | _CYLINDER_PROPS:
                raise ValueError(
                    f"Property '{prop}' is not whitelisted. "
                    f"Box: {_BOX_PROPS}; Cylinder: {_CYLINDER_PROPS}"
                )
        if "value" in params and params["value"] <= 0:
            raise ValueError("value must be positive")
    elif op == "set_placement":
        for key in ("x", "y", "z"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        rotation_axis = params.get("rotation_axis")
        rotation_angle_deg = params.get("rotation_angle_deg")
        rotation_quaternion = params.get("rotation_quaternion")
        has_axis_angle = rotation_axis is not None or rotation_angle_deg is not None
        has_quaternion = rotation_quaternion is not None
        if has_axis_angle and has_quaternion:
            raise ValueError(
                "rotation_axis/rotation_angle_deg and rotation_quaternion are "
                "mutually exclusive; provide only one rotation form."
            )
        if has_axis_angle:
            if rotation_axis is None or rotation_angle_deg is None:
                raise ValueError(
                    "rotation_axis and rotation_angle_deg must both be provided "
                    "when using axis-angle rotation."
                )
            if not isinstance(rotation_axis, list) or len(rotation_axis) != 3:
                raise ValueError("rotation_axis must be a list of 3 numbers [x, y, z].")
            for c in rotation_axis:
                try:
                    cval = float(c)
                except (TypeError, ValueError):
                    raise ValueError("rotation_axis components must be numeric.")
                if not math.isfinite(cval):
                    raise ValueError("rotation_axis components must be finite numbers.")
            magnitude = math.sqrt(sum(float(c) * float(c) for c in rotation_axis))
            if magnitude == 0.0:
                raise ValueError("rotation_axis must be a non-zero vector.")
            try:
                angle_val = float(rotation_angle_deg)
            except (TypeError, ValueError):
                raise ValueError("rotation_angle_deg must be numeric.")
            if not math.isfinite(angle_val):
                raise ValueError("rotation_angle_deg must be a finite number.")
        if has_quaternion:
            if not isinstance(rotation_quaternion, list) or len(rotation_quaternion) != 4:
                raise ValueError("rotation_quaternion must be a list of 4 numbers [x, y, z, w].")
            for c in rotation_quaternion:
                try:
                    cval = float(c)
                except (TypeError, ValueError):
                    raise ValueError("rotation_quaternion components must be numeric.")
                if not math.isfinite(cval):
                    raise ValueError("rotation_quaternion components must be finite numbers.")
            magnitude = math.sqrt(sum(float(c) * float(c) for c in rotation_quaternion))
            if magnitude == 0.0:
                raise ValueError("rotation_quaternion must be a non-zero quaternion.")
            if abs(magnitude - 1.0) > 1e-6:
                raise ValueError(
                    f"rotation_quaternion must be unit-length (magnitude {magnitude:.6f}, expected 1.0)."
                )
    elif op == "create_wire":
        if not params.get("wire_name", "").strip():
            raise ValueError("wire_name must not be empty.")
        segments = params.get("segments")
        helix = params.get("helix")
        closed = params.get("closed", False)
        if not isinstance(closed, bool):
            raise ValueError("closed must be a boolean.")
        if helix is not None:
            # Analytical helix mode: mutually exclusive with points/segments/closed.
            if not isinstance(helix, dict):
                raise ValueError("helix must be an object.")
            if segments is not None:
                raise ValueError("helix is mutually exclusive with segments.")
            if params.get("points"):
                raise ValueError("helix is mutually exclusive with points.")
            if closed:
                raise ValueError("helix is mutually exclusive with closed.")
            if "radius" not in helix:
                raise ValueError("helix.radius is required.")
            try:
                radius = float(helix.get("radius"))
            except (TypeError, ValueError):
                raise ValueError("helix.radius must be numeric.")
            if not math.isfinite(radius) or radius <= 0:
                raise ValueError("helix.radius must be positive finite.")
            pitch_raw = helix.get("pitch")
            height_raw = helix.get("height")
            turns_raw = helix.get("turns")
            provided = [v is not None for v in (pitch_raw, height_raw, turns_raw)]
            if sum(provided) != 2:
                raise ValueError("helix requires exactly two of pitch, height, turns.")
            try:
                pitch = None if pitch_raw is None else float(pitch_raw)
                height = None if height_raw is None else float(height_raw)
                turns = None if turns_raw is None else float(turns_raw)
            except (TypeError, ValueError):
                raise ValueError("helix pitch/height/turns must be numeric.")
            for val, name in ((pitch, "pitch"), (height, "height"), (turns, "turns")):
                if val is not None and (not math.isfinite(val) or val <= 0):
                    raise ValueError("helix." + name + " must be positive finite.")
        elif segments is not None:
            if not isinstance(segments, list) or len(segments) < 1:
                raise ValueError("segments must be a non-empty list of wire segments.")
            for idx, seg in enumerate(segments):
                if not isinstance(seg, dict):
                    raise ValueError(f"segments[{idx}] must be an object.")
                if seg.get("type") not in ("line", "arc"):
                    raise ValueError(f"segments[{idx}].type must be 'line' or 'arc'.")
                for key in ("start", "end"):
                    pt = seg.get(key)
                    if not isinstance(pt, dict):
                        raise ValueError(f"segments[{idx}].{key} must be an object with 'x', 'y', 'z'.")
                    for c in ("x", "y", "z"):
                        try:
                            val = float(pt.get(c))
                        except (TypeError, ValueError):
                            raise ValueError(f"segments[{idx}].{key}.{c} must be numeric.")
                        if not math.isfinite(val):
                            raise ValueError(f"segments[{idx}].{key}.{c} must be finite.")
                if seg.get("type") == "arc":
                    mid = seg.get("middle")
                    if not isinstance(mid, dict):
                        raise ValueError(f"segments[{idx}].middle is required for arc segments.")
                    for c in ("x", "y", "z"):
                        try:
                            val = float(mid.get(c))
                        except (TypeError, ValueError):
                            raise ValueError(f"segments[{idx}].middle.{c} must be numeric.")
                        if not math.isfinite(val):
                            raise ValueError(f"segments[{idx}].middle.{c} must be finite.")
        else:
            points = params.get("points")
            if not isinstance(points, list) or len(points) < 2:
                raise ValueError("points must be a list of at least 2 {x, y, z} objects.")
            seen = []
            for idx, pt in enumerate(points):
                if not isinstance(pt, dict):
                    raise ValueError(f"points[{idx}] must be an object with 'x', 'y', 'z'.")
                try:
                    px = float(pt.get("x"))
                    py = float(pt.get("y"))
                    pz = float(pt.get("z"))
                except (TypeError, ValueError):
                    raise ValueError(f"points[{idx}] coordinates must be numeric.")
                for name, val in (("x", px), ("y", py), ("z", pz)):
                    if not math.isfinite(val):
                        raise ValueError(f"points[{idx}].{name} must be a finite number.")
                seen.append((px, py, pz))
            pair_count = len(seen) if closed else len(seen) - 1
            for i in range(pair_count):
                if seen[i] == seen[(i + 1) % len(seen)]:
                    raise ValueError(
                        f"points[{i}] and points[{(i + 1) % len(seen)}] are identical (zero-length segment)."
                    )
    elif op == "boolean_cut":
        if "base_object" in params and "tool_object" in params and params["base_object"] == params["tool_object"]:
            raise ValueError("base_object and tool_object must be different")
    elif op == "tubular_coil":
        for key, default in (("coil_radius", 10), ("tube_radius", 2), ("num_turns", 5), ("pitch", 5)):
            if params.get(key, default) <= 0:
                raise ValueError(f"{key} must be positive")
    elif op == "freecad_sweep_wire":
        spine_type = params.get("spine_type", "wire")
        if not isinstance(spine_type, str) or spine_type.strip().lower() not in ("wire", "helix"):
            raise ValueError("spine_type must be 'wire' or 'helix'.")
        spine_type = spine_type.strip().lower()
        object_name = params.get("object_name", "ProcessCoilTube")
        if not isinstance(object_name, str) or not object_name.strip():
            raise ValueError("object_name must be a non-empty string.")
        diameter_raw = params.get("diameter")
        if isinstance(diameter_raw, bool):
            raise ValueError("diameter must be a finite number.")
        try:
            diameter = float(diameter_raw)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("diameter must be a finite number.")
        if not math.isfinite(diameter) or diameter <= 0:
            raise ValueError("diameter must be a positive finite number.")
        inner_diameter_raw = params.get("inner_diameter")
        if inner_diameter_raw is not None:
            if isinstance(inner_diameter_raw, bool):
                raise ValueError("inner_diameter must be a finite number.")
            try:
                inner_diameter = float(inner_diameter_raw)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("inner_diameter must be a finite number.")
            if not math.isfinite(inner_diameter):
                raise ValueError("inner_diameter must be a finite number.")
            if inner_diameter <= 0:
                raise ValueError("inner_diameter must be positive.")
            if inner_diameter >= diameter:
                raise ValueError("inner_diameter must be strictly smaller than diameter.")

        def sweep_number(name: str, positive: bool, *, default: Any = None) -> float:
            raw = params.get(name, default)
            if isinstance(raw, bool):
                raise ValueError(f"{name} must be a finite number.")
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"{name} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number.")
            if positive and value <= 0:
                raise ValueError(f"{name} must be positive.")
            return value

        if spine_type == "wire":
            spine_name = params.get("spine_object_name")
            if not isinstance(spine_name, str) or not spine_name.strip():
                raise ValueError("spine_object_name must be a non-empty string.")
        else:
            sweep_number("helix_radius", positive=True)
            sweep_number("helix_pitch", positive=True)
            sweep_number("helix_height", positive=True)
            sweep_number("helix_start_z", positive=False, default=0.0)
            handedness = params.get("helix_handedness", "right")
            if not isinstance(handedness, str) or handedness.strip().lower() not in ("right", "left"):
                raise ValueError("helix_handedness must be 'right' or 'left'.")
    elif op == "create_sketch":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        principal_plane = params.get("principal_plane", None)
        if principal_plane is not None and str(principal_plane).upper() not in ("XY", "XZ", "YZ"):
            raise ValueError("principal_plane must be one of 'XY', 'XZ', or 'YZ'.")
        local_offset = params.get("local_offset", None)
        if local_offset is not None:
            if not isinstance(local_offset, list) or len(local_offset) != 3:
                raise ValueError("local_offset must be a list of three numbers.")
            for value in local_offset:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("local_offset must contain only numbers.")
                if not math.isfinite(float(value)):
                    raise ValueError("local_offset must contain only finite numbers.")
    elif op == "sketch_add_rectangle":
        for key in ("x", "y", "width", "height"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        if params["width"] <= 0:
            raise ValueError("width must be positive")
        if params["height"] <= 0:
            raise ValueError("height must be positive")
    elif op == "sketch_add_circle":
        for key in ("center_x", "center_y", "radius"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        if params["radius"] <= 0:
            raise ValueError("radius must be positive")
    elif op == "sketch_add_triangle":
        for key in ("x1", "y1", "x2", "y2", "x3", "y3"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
    elif op == "sketch_add_ellipse":
        for key in ("center_x", "center_y", "major_radius", "minor_radius"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        if params["major_radius"] <= 0:
            raise ValueError("major_radius must be positive")
        if params["minor_radius"] <= 0:
            raise ValueError("minor_radius must be positive")
    elif op == "sketch_add_regular_polygon":
        for key in ("center_x", "center_y", "radius"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        if params["radius"] <= 0:
            raise ValueError("radius must be positive")
        try:
            sides = int(params.get("sides"))
        except (TypeError, ValueError):
            raise ValueError("sides must be an integer.")
        if sides < 3:
            raise ValueError("sides must be at least 3.")
        if sides > MAX_POLYGON_SIDES:
            raise ValueError(f"sides must not exceed {MAX_POLYGON_SIDES}.")
        # rotation_deg defaults to 0 if omitted.
        try:
            rotation_val = float(params.get("rotation_deg", 0))
        except (TypeError, ValueError):
            raise ValueError("rotation_deg must be a finite number.")
        if not math.isfinite(rotation_val):
            raise ValueError("rotation_deg must be a finite number.")
    elif op == "sketch_add_polygon":
        vertices = params.get("vertices")
        if not isinstance(vertices, list) or len(vertices) < 3:
            raise ValueError("vertices must be a list of at least 3 {x, y} objects.")
        for idx, v in enumerate(vertices):
            if not isinstance(v, dict):
                raise ValueError(f"vertices[{idx}] must be an object with 'x' and 'y'.")
            for key in ("x", "y"):
                try:
                    value = float(v.get(key))
                except (TypeError, ValueError):
                    raise ValueError(f"vertices[{idx}] {key} must be a finite number.")
                if not math.isfinite(value):
                    raise ValueError(f"vertices[{idx}] {key} must be a finite number.")
    elif op == "inspect_sketch":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
    elif op == "sketch_add_constraint":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        constraint_type = params.get("constraint_type", "")
        supported_types = ("Horizontal", "Vertical", "Distance", "Radius", "Diameter", "Angle")
        if constraint_type not in supported_types:
            raise ValueError(
                f"constraint_type '{constraint_type}' is not supported. "
                f"Supported types: {', '.join(supported_types)}."
            )
        first_index = params.get("first_geometry_index")
        if isinstance(first_index, bool) or not isinstance(first_index, int):
            raise ValueError("first_geometry_index must be an integer (boolean values are not accepted).")
        if first_index < 0:
            raise ValueError("first_geometry_index must be non-negative.")
        second_index = params.get("second_geometry_index")
        if second_index is not None:
            if isinstance(second_index, bool) or not isinstance(second_index, int):
                raise ValueError("second_geometry_index must be an integer (boolean values are not accepted).")
            if second_index < 0:
                raise ValueError("second_geometry_index must be non-negative.")
        if constraint_type in ("Distance", "Radius", "Diameter", "Angle"):
            if params.get("value") is None:
                raise ValueError(f"constraint_type '{constraint_type}' requires a value.")
            try:
                value_val = float(params.get("value"))
            except (TypeError, ValueError):
                raise ValueError(f"constraint_type '{constraint_type}' value must be a finite number.")
            if not math.isfinite(value_val):
                raise ValueError(f"constraint_type '{constraint_type}' value must be a finite number.")
    elif op == "sketch_delete_geometry":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
    elif op == "sketch_delete_constraint":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        constraint_index = params.get("constraint_index")
        if isinstance(constraint_index, bool) or not isinstance(constraint_index, int):
            raise ValueError("constraint_index must be an integer (boolean values are not accepted).")
    elif op == "sketch_edit_constraint":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        constraint_index = params.get("constraint_index")
        if isinstance(constraint_index, bool) or not isinstance(constraint_index, int):
            raise ValueError("constraint_index must be an integer (boolean values are not accepted).")
        constraint_type = params.get("constraint_type", "")
        supported_types = ("Horizontal", "Vertical", "Distance", "Radius", "Diameter", "Angle")
        if constraint_type not in supported_types:
            raise ValueError(
                f"constraint_type '{constraint_type}' is not supported. "
                f"Supported types: {', '.join(supported_types)}."
            )
        first_index = params.get("first_geometry_index")
        if isinstance(first_index, bool) or not isinstance(first_index, int):
            raise ValueError("first_geometry_index must be an integer (boolean values are not accepted).")
        if first_index < 0:
            raise ValueError("first_geometry_index must be non-negative.")
        second_index = params.get("second_geometry_index")
        if second_index is not None:
            if isinstance(second_index, bool) or not isinstance(second_index, int):
                raise ValueError("second_geometry_index must be an integer (boolean values are not accepted).")
            if second_index < 0:
                raise ValueError("second_geometry_index must be non-negative.")
        if constraint_type in ("Distance", "Radius", "Diameter", "Angle"):
            if params.get("value") is None:
                raise ValueError(f"constraint_type '{constraint_type}' requires a value.")
            try:
                value_val = float(params.get("value"))
            except (TypeError, ValueError):
                raise ValueError(f"constraint_type '{constraint_type}' value must be a finite number.")
            if not math.isfinite(value_val):
                raise ValueError(f"constraint_type '{constraint_type}' value must be a finite number.")
    elif op == "sketch_edit_line":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        for key in ("start_x", "start_y", "end_x", "end_y"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
    elif op == "sketch_edit_circle":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        for key in ("center_x", "center_y", "radius"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        if params["radius"] <= 0:
            raise ValueError("radius must be positive")
    elif op == "sketch_edit_ellipse":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        converted = {}
        for key in ("center_x", "center_y", "major_radius", "minor_radius"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
            converted[key] = value
        # rotation_deg defaults to 0 when omitted.
        raw_rotation = params.get("rotation_deg", 0)
        if raw_rotation is None:
            raw_rotation = 0
        try:
            rotation_val = float(raw_rotation)
        except (TypeError, ValueError):
            raise ValueError("rotation_deg must be a finite number.")
        if not math.isfinite(rotation_val):
            raise ValueError("rotation_deg must be a finite number.")
        converted["rotation_deg"] = rotation_val
        if converted["major_radius"] <= 0:
            raise ValueError("major_radius must be positive")
        if converted["minor_radius"] <= 0:
            raise ValueError("minor_radius must be positive")
        if converted["major_radius"] < converted["minor_radius"]:
            raise ValueError("major_radius must be greater than or equal to minor_radius")
    elif op == "sketch_edit_rectangle":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        converted = {}
        for key in ("x", "y", "width", "height"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
            converted[key] = value
        raw_rotation = params.get("rotation_deg", 0)
        if raw_rotation is None:
            raw_rotation = 0
        try:
            rotation_val = float(raw_rotation)
        except (TypeError, ValueError):
            raise ValueError("rotation_deg must be a finite number.")
        if not math.isfinite(rotation_val):
            raise ValueError("rotation_deg must be a finite number.")
        converted["rotation_deg"] = rotation_val
        if converted["width"] <= 0:
            raise ValueError("width must be positive")
        if converted["height"] <= 0:
            raise ValueError("height must be positive")
    elif op == "sketch_edit_triangle":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        vertices = params.get("vertices")
        if not isinstance(vertices, list) or len(vertices) != 3:
            raise ValueError("vertices must be a list of exactly three {x, y} objects.")
        for i, v in enumerate(vertices):
            if not isinstance(v, dict) or "x" not in v or "y" not in v:
                raise ValueError(f"vertices[{i}] must be an object with 'x' and 'y' keys.")
            for name in ("x", "y"):
                try:
                    value = float(v[name])
                except (TypeError, ValueError):
                    raise ValueError(f"vertices[{i}].{name} must be a finite number.")
                if not math.isfinite(value):
                    raise ValueError(f"vertices[{i}].{name} must be a finite number.")
    elif op == "sketch_edit_regular_polygon":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        converted = {}
        for key in ("center_x", "center_y", "radius"):
            try:
                value = float(params.get(key))
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a finite number.")
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
            converted[key] = value
        raw_rotation = params.get("rotation_deg", 0)
        if raw_rotation is None:
            raw_rotation = 0
        try:
            rotation_val = float(raw_rotation)
        except (TypeError, ValueError):
            raise ValueError("rotation_deg must be a finite number.")
        if not math.isfinite(rotation_val):
            raise ValueError("rotation_deg must be a finite number.")
        converted["rotation_deg"] = rotation_val
        if converted["radius"] <= 0:
            raise ValueError("radius must be positive")
        sides = params.get("sides")
        if isinstance(sides, bool) or not isinstance(sides, int):
            raise ValueError("sides must be an integer (boolean values are not accepted).")
        if sides < 3:
            raise ValueError("sides must be at least 3.")
    elif op == "sketch_edit_polygon":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        geometry_index = params.get("geometry_index")
        if isinstance(geometry_index, bool) or not isinstance(geometry_index, int):
            raise ValueError("geometry_index must be an integer (boolean values are not accepted).")
        vertices = params.get("vertices")
        if not isinstance(vertices, list) or len(vertices) < 3:
            raise ValueError("vertices must be a list of at least 3 {x, y} objects.")
        for i, v in enumerate(vertices):
            if not isinstance(v, dict) or "x" not in v or "y" not in v:
                raise ValueError(f"vertices[{i}] must be an object with 'x' and 'y' keys.")
            for name in ("x", "y"):
                try:
                    value = float(v[name])
                except (TypeError, ValueError):
                    raise ValueError(f"vertices[{i}].{name} must be a finite number.")
                if not math.isfinite(value):
                    raise ValueError(f"vertices[{i}].{name} must be a finite number.")
    elif op == "sketch_pad":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        try:
            length_val = float(params.get("length"))
        except (TypeError, ValueError):
            raise ValueError("length must be a finite number.")
        if not math.isfinite(length_val):
            raise ValueError("length must be a finite number.")
        if length_val <= 0:
            raise ValueError("length must be positive")
        reversed_param = params.get("reversed", False)
        if not isinstance(reversed_param, bool):
            raise ValueError("reversed must be a boolean.")
        profile = params.get("profile", None)
        if profile is not None:
            if not isinstance(profile, str) or not profile.strip():
                raise ValueError("profile must be a non-empty string naming a closed wire.")
    elif op == "sketch_pocket":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        try:
            length_val = float(params.get("length"))
        except (TypeError, ValueError):
            raise ValueError("length must be a finite number.")
        if not math.isfinite(length_val):
            raise ValueError("length must be a finite number.")
        if length_val <= 0:
            raise ValueError("length must be positive")
        reversed_param = params.get("reversed", False)
        if not isinstance(reversed_param, bool):
            raise ValueError("reversed must be a boolean.")
        profile = params.get("profile", None)
        if profile is not None:
            if not isinstance(profile, str) or not profile.strip():
                raise ValueError("profile must be a non-empty string naming a closed wire.")
    elif op == "sketch_attach_support":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        if not params.get("support_object_name", "").strip():
            raise ValueError("support_object_name must not be empty.")
        if not params.get("support_subname", "").strip():
            raise ValueError("support_subname must not be empty.")
        map_mode = params.get("map_mode", "FlatFace")
        if map_mode not in ("FlatFace",):
            raise ValueError(
                f"map_mode '{map_mode}' is not supported. Supported values: FlatFace."
            )
    elif op == "sketch_add_external_geometry":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        if not params.get("source_object_name", "").strip():
            raise ValueError("source_object_name must not be empty.")
        if not params.get("source_subname", "").strip():
            raise ValueError("source_subname must not be empty.")
        defining = params.get("defining", False)
        intersection = params.get("intersection", False)
        if not isinstance(defining, bool):
            raise ValueError("defining must be a boolean.")
        if not isinstance(intersection, bool):
            raise ValueError("intersection must be a boolean.")
    elif op == "sketch_revolution":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        axis = params.get("axis", "")
        if axis not in ("X_Axis", "Y_Axis", "Z_Axis"):
            raise ValueError("axis must be one of 'X_Axis', 'Y_Axis', 'Z_Axis'.")
        try:
            angle_val = float(params.get("angle"))
        except (TypeError, ValueError):
            raise ValueError("angle must be a finite number.")
        if not math.isfinite(angle_val):
            raise ValueError("angle must be a finite number.")
        if angle_val <= 0:
            raise ValueError("angle must be positive.")
        if angle_val > 360:
            raise ValueError("angle must not exceed 360 degrees.")
    elif op == "sketch_groove":
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        axis = params.get("axis", "")
        if axis not in ("X_Axis", "Y_Axis", "Z_Axis"):
            raise ValueError("axis must be one of 'X_Axis', 'Y_Axis', 'Z_Axis'.")
        try:
            angle_val = float(params.get("angle"))
        except (TypeError, ValueError):
            raise ValueError("angle must be a finite number.")
        if not math.isfinite(angle_val):
            raise ValueError("angle must be a finite number.")
        if angle_val <= 0:
            raise ValueError("angle must be positive.")
        if angle_val > 360:
            raise ValueError("angle must not exceed 360 degrees.")
    elif op == "sketch_additive_pipe":
        if not params.get("body_name", "").strip():
            raise ValueError("body_name must not be empty.")
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        if not params.get("spine_object_name", "").strip():
            raise ValueError("spine_object_name must not be empty.")
        if not params.get("pipe_name", "").strip():
            raise ValueError("pipe_name must not be empty.")
        spine_subname = params.get("spine_subname")
        if spine_subname is not None and not isinstance(spine_subname, str):
            raise ValueError("spine_subname must be a string when provided.")
    elif op == "sketch_subtractive_pipe":
        if not params.get("body_name", "").strip():
            raise ValueError("body_name must not be empty.")
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        if not params.get("spine_object_name", "").strip():
            raise ValueError("spine_object_name must not be empty.")
        if not params.get("pipe_name", "").strip():
            raise ValueError("pipe_name must not be empty.")
        spine_subname = params.get("spine_subname")
        if spine_subname is not None and not isinstance(spine_subname, str):
            raise ValueError("spine_subname must be a string when provided.")
    elif op == "sketch_helix":
        if not params.get("body_name", "").strip():
            raise ValueError("body_name must not be empty.")
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        if not params.get("feature_name", "").strip():
            raise ValueError("feature_name must not be empty.")
        operation = params.get("operation", "additive")
        if operation not in ("additive", "subtractive"):
            raise ValueError("operation must be 'additive' or 'subtractive'.")
        handedness = params.get("handedness", "right")
        if handedness not in ("right", "left"):
            raise ValueError("handedness must be 'right' or 'left'.")
        reference_axis = params.get("reference_axis")
        if reference_axis is not None:
            if not isinstance(reference_axis, str) or "." not in reference_axis:
                raise ValueError("reference_axis must be '<object>.<subelement>'.")
        provided = sum(
            1 for k in ("pitch", "height", "turns")
            if isinstance(params.get(k), (int, float)) and not isinstance(params.get(k), bool)
        )
        if provided != 2:
            raise ValueError("exactly two of pitch, height and turns must be provided.")
        for k in ("pitch", "height", "turns"):
            v = params.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
                raise ValueError("%s must be a positive number." % k)
            if v is not None and not math.isfinite(float(v)):
                raise ValueError("%s must be finite." % k)
    elif op == "sketch_additive_loft":
        if not params.get("body_name", "").strip():
            raise ValueError("body_name must not be empty.")
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        section_names = params.get("section_names")
        if not isinstance(section_names, list) or len(section_names) == 0:
            raise ValueError("section_names must be a non-empty list of section sketch names.")
        seen_sections = set()
        for i, sname in enumerate(section_names):
            if isinstance(sname, bool) or not isinstance(sname, str) or not sname.strip():
                raise ValueError(f"section_names[{i}] must be a non-empty string.")
            if sname.strip() in seen_sections:
                raise ValueError(f"section_names[{i}] '{sname}' appears more than once.")
            seen_sections.add(sname.strip())
        loft_name = params.get("loft_name", "")
        if not str(loft_name).strip():
            raise ValueError("loft_name must not be empty.")
        ruled = params.get("ruled", False)
        if not isinstance(ruled, bool):
            raise ValueError("ruled must be a boolean.")
        closed = params.get("closed", False)
        if not isinstance(closed, bool):
            raise ValueError("closed must be a boolean.")
    elif op == "sketch_subtractive_loft":
        if not params.get("body_name", "").strip():
            raise ValueError("body_name must not be empty.")
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        section_names = params.get("section_names")
        if not isinstance(section_names, list) or len(section_names) == 0:
            raise ValueError("section_names must be a non-empty list of section sketch names.")
        seen_sections = set()
        for i, sname in enumerate(section_names):
            if isinstance(sname, bool) or not isinstance(sname, str) or not sname.strip():
                raise ValueError(f"section_names[{i}] must be a non-empty string.")
            if sname.strip() in seen_sections:
                raise ValueError(f"section_names[{i}] '{sname}' appears more than once.")
            seen_sections.add(sname.strip())
        loft_name = params.get("loft_name", "")
        if not str(loft_name).strip():
            raise ValueError("loft_name must not be empty.")
        ruled = params.get("ruled", False)
        if not isinstance(ruled, bool):
            raise ValueError("ruled must be a boolean.")
        closed = params.get("closed", False)
        if not isinstance(closed, bool):
            raise ValueError("closed must be a boolean.")
    elif op == "sketch_hole":
        if not params.get("body_name", "").strip():
            raise ValueError("body_name must not be empty.")
        if not params.get("sketch_name", "").strip():
            raise ValueError("sketch_name must not be empty.")
        if not params.get("base_object_name", "").strip():
            raise ValueError("base_object_name must not be empty.")
        if not params.get("base_subname", "").strip():
            raise ValueError("base_subname must not be empty.")
        try:
            diameter_val = float(params.get("diameter"))
        except (TypeError, ValueError):
            raise ValueError("diameter must be a finite number.")
        if not math.isfinite(diameter_val):
            raise ValueError("diameter must be a finite number.")
        if diameter_val <= 0:
            raise ValueError("diameter must be positive.")
        try:
            depth_val = float(params.get("depth"))
        except (TypeError, ValueError):
            raise ValueError("depth must be a finite number.")
        if not math.isfinite(depth_val):
            raise ValueError("depth must be a finite number.")
        if depth_val <= 0:
            raise ValueError("depth must be positive.")
        hole_name = params.get("hole_name", "")
        if not str(hole_name).strip():
            raise ValueError("hole_name must not be empty.")
    elif op == "partdesign_fillet":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        edge_indices = params.get("edge_indices")
        if not isinstance(edge_indices, list) or len(edge_indices) == 0:
            raise ValueError("edge_indices must be a non-empty list of edge indices.")
        seen = set()
        for i, idx in enumerate(edge_indices):
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ValueError(f"edge_indices[{i}] must be an integer (boolean values are not accepted).")
            if idx <= 0:
                raise ValueError(f"edge_indices[{i}] must be a positive integer.")
            if idx in seen:
                raise ValueError(f"edge_indices[{i}] is a duplicate edge index: {idx}.")
            seen.add(idx)
        try:
            radius_val = float(params.get("radius"))
        except (TypeError, ValueError):
            raise ValueError("radius must be a finite number.")
        if not math.isfinite(radius_val):
            raise ValueError("radius must be a finite number.")
        if radius_val <= 0:
            raise ValueError("radius must be positive")
    elif op == "partdesign_chamfer":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        edge_indices = params.get("edge_indices")
        if not isinstance(edge_indices, list) or len(edge_indices) == 0:
            raise ValueError("edge_indices must be a non-empty list of edge indices.")
        seen = set()
        for i, idx in enumerate(edge_indices):
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ValueError(f"edge_indices[{i}] must be an integer (boolean values are not accepted).")
            if idx <= 0:
                raise ValueError(f"edge_indices[{i}] must be a positive integer.")
            if idx in seen:
                raise ValueError(f"edge_indices[{i}] is a duplicate edge index: {idx}.")
            seen.add(idx)
        try:
            size_val = float(params.get("size"))
        except (TypeError, ValueError):
            raise ValueError("size must be a finite number.")
        if not math.isfinite(size_val):
            raise ValueError("size must be a finite number.")
        if size_val <= 0:
            raise ValueError("size must be positive")
    elif op == "partdesign_linear_pattern":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        direction = params.get("direction")
        if direction not in ("X_Axis", "Y_Axis", "Z_Axis"):
            raise ValueError("direction must be one of 'X_Axis', 'Y_Axis', or 'Z_Axis'.")
        try:
            length_val = float(params.get("length"))
        except (TypeError, ValueError):
            raise ValueError("length must be a finite number.")
        if not math.isfinite(length_val):
            raise ValueError("length must be a finite number.")
        if length_val <= 0:
            raise ValueError("length must be positive")
        occurrences = params.get("occurrences")
        if isinstance(occurrences, bool) or not isinstance(occurrences, int):
            raise ValueError("occurrences must be an integer (boolean values are not accepted).")
        if occurrences < 2:
            raise ValueError("occurrences must be an integer greater than or equal to 2.")
    elif op == "partdesign_polar_pattern":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        axis_reference = params.get("axis_reference") or ""
        use_explicit_axis = bool(axis_reference.strip())
        if not use_explicit_axis:
            axis = params.get("axis")
            if axis not in ("X_Axis", "Y_Axis", "Z_Axis"):
                raise ValueError("axis must be one of 'X_Axis', 'Y_Axis', or 'Z_Axis'.")
        else:
            # Validate axis_reference format: '<object_name>.<subelement>' or
            # '<body_name>.Origin.<axis_name>'
            parts = [p.strip() for p in axis_reference.split(".")]
            if len(parts) < 2:
                raise ValueError(
                    "axis_reference must be in '<object_name>.<subelement>' or "
                    "'<body_name>.Origin.<axis_name>' format "
                    "(e.g. 'Pad.Edge1' or 'Body.Origin.Z_Axis')."
                )
            is_origin_axis = (
                len(parts) == 3
                and parts[1] == "Origin"
                and parts[2] in ("X_Axis", "Y_Axis", "Z_Axis")
            )
            if is_origin_axis:
                if not parts[0]:
                    raise ValueError(
                        "axis_reference must have a body name."
                    )
            else:
                if not parts[0] or not parts[-1]:
                    raise ValueError(
                        "axis_reference must have both an object name and a subelement."
                    )
        try:
            angle_val = float(params.get("angle"))
        except (TypeError, ValueError):
            raise ValueError("angle must be a finite number.")
        if not math.isfinite(angle_val):
            raise ValueError("angle must be a finite number.")
        if angle_val <= 0:
            raise ValueError("angle must be positive")
        if angle_val > 360:
            raise ValueError("angle must be at most 360 degrees.")
        occurrences = params.get("occurrences")
        if isinstance(occurrences, bool) or not isinstance(occurrences, int):
            raise ValueError("occurrences must be an integer (boolean values are not accepted).")
        if occurrences < 2:
            raise ValueError("occurrences must be an integer greater than or equal to 2.")
    elif op == "partdesign_mirrored":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        plane = params.get("plane")
        if plane not in ("XY_Plane", "XZ_Plane", "YZ_Plane"):
            raise ValueError("plane must be one of 'XY_Plane', 'XZ_Plane', or 'YZ_Plane'.")
    elif op == "partdesign_thickness":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        thickness = params.get("thickness")
        try:
            thickness_val = float(thickness)
        except (TypeError, ValueError):
            raise ValueError("thickness must be a finite number.")
        if not math.isfinite(thickness_val):
            raise ValueError("thickness must be a finite number.")
        if thickness_val <= 0:
            raise ValueError("thickness must be positive")
        reversed_param = params.get("reversed", False)
        if isinstance(reversed_param, bool) is False:
            raise ValueError("reversed must be a boolean (boolean values are not accepted).")
        faces = params.get("faces", [])
        if faces is None:
            faces = []
        if not isinstance(faces, list):
            raise ValueError("faces must be a list of 1-based face indices.")
        seen_faces: set[int] = set()
        for i, f in enumerate(faces):
            if isinstance(f, bool) or not isinstance(f, int):
                raise ValueError(f"faces[{i}] must be an integer (boolean values are not accepted).")
            if f in seen_faces:
                raise ValueError(f"faces[{i}] is a duplicate face index: {f}.")
            seen_faces.add(f)
            if f < 1:
                raise ValueError(f"faces[{i}] must be >= 1: {f}.")
    elif op == "shape_to_shape":
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        if not params.get("second_object_name", "").strip():
            raise ValueError("second_object_name must not be empty.")
        if params["object_name"] == params["second_object_name"]:
            raise ValueError("object_name and second_object_name must be different.")
    elif op == "copy_shape":
        if not params.get("source_document_id", "").strip():
            raise ValueError("source_document_id must not be empty.")
        if not params.get("source_object_name", "").strip():
            raise ValueError("source_object_name must not be empty.")
        if not params.get("target_document_id", "").strip():
            raise ValueError("target_document_id must not be empty.")
        if not params.get("target_object_name", "").strip():
            raise ValueError("target_object_name must not be empty.")
        if params["source_document_id"] == params["target_document_id"] and \
           params["source_object_name"] == params["target_object_name"]:
            raise ValueError("source and target object names must differ when copying within the same document.")
    elif op in ("assembly_create", "assembly_add_component", "assembly_create_joint",
                "assembly_ground_component", "assembly_solve", "assembly_inspect"):
        if op == "assembly_add_component":
            if not params.get("assembly_name", "").strip():
                raise ValueError("assembly_name must not be empty.")
            if not params.get("object_name", "").strip():
                raise ValueError("object_name must not be empty.")
        elif op == "assembly_create_joint":
            if not params.get("assembly_name", "").strip():
                raise ValueError("assembly_name must not be empty.")
            if not params.get("joint_name", "").strip():
                raise ValueError("joint_name must not be empty.")
            joint_type = params.get("joint_type", "")
            supported_joint_types = ("Fixed", "Revolute")
            if joint_type not in supported_joint_types:
                raise ValueError(
                    f"joint_type '{joint_type}' is not supported. "
                    f"Supported types: {', '.join(supported_joint_types)}."
                )
            if not params.get("component1", "").strip():
                raise ValueError("component1 must not be empty.")
            if not params.get("component2", "").strip():
                raise ValueError("component2 must not be empty.")
            if params["component1"] == params["component2"]:
                raise ValueError("component1 and component2 must be different.")
            for side in ("refs1", "refs2"):
                refs = params.get(side)
                if not isinstance(refs, list) or not refs:
                    raise ValueError(
                        f"{side} must be a non-empty list of subelement names (e.g. ['Face6', 'Vertex7'])."
                    )
                for i, item in enumerate(refs):
                    if not isinstance(item, str) or not item.strip():
                        raise ValueError(f"{side}[{i}] must be a non-empty subelement name string.")
        elif op == "assembly_ground_component":
            if not params.get("assembly_name", "").strip():
                raise ValueError("assembly_name must not be empty.")
            if not params.get("component_name", "").strip():
                raise ValueError("component_name must not be empty.")
        elif op == "assembly_solve":
            if not params.get("assembly_name", "").strip():
                raise ValueError("assembly_name must not be empty.")
        elif op == "assembly_inspect":
            if not params.get("assembly_name", "").strip():
                raise ValueError("assembly_name must not be empty.")
    elif op in ("custom_property_add", "custom_property_get", "custom_property_set"):
        if not params.get("document_id", "").strip():
            raise ValueError("document_id must not be empty.")
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        if op in ("custom_property_add", "custom_property_set"):
            if not params.get("property_name", "").strip():
                raise ValueError("property_name must not be empty.")
        if op == "custom_property_add":
            ptype = params.get("property_type", "")
            supported = {"App::PropertyString","App::PropertyFloat","App::PropertyInteger","App::PropertyBool","App::PropertyLength","App::PropertyPressure"}
            if ptype not in supported:
                raise ValueError("property_type '%s' is not supported." % ptype)
    elif op == "design_table_apply":
        if not params.get("document_id", "").strip():
            raise ValueError("document_id must not be empty.")
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        if not params.get("table_id", "").strip():
            raise ValueError("table_id must not be empty.")
        if not params.get("config_name", "").strip():
            raise ValueError("config_name must not be empty.")
    elif op in ("design_table_create", "design_table_inspect", "design_table_lookup"):
        if op == "design_table_create":
            if not params.get("template_id", "").strip():
                raise ValueError("template_id must not be empty.")
            if not params.get("table_id", "").strip():
                raise ValueError("table_id must not be empty.")
        if op in ("design_table_inspect", "design_table_lookup"):
            if not params.get("table_id", "").strip():
                raise ValueError("table_id must not be empty.")
    elif op == "manufacturing_import_step":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
        if not str(params.get("step_path", "")).strip():
            raise ValueError("step_path must not be empty.")
    elif op == "manufacturing_export_stl":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
        object_names = params.get("object_names")
        if not isinstance(object_names, list) or len(object_names) == 0:
            raise ValueError("object_names must be a non-empty list of object names.")
        for i, name in enumerate(object_names):
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"object_names[{i}] must be a non-empty string.")
        stl_path = params.get("stl_path")
        if stl_path is not None and (not isinstance(stl_path, str) or not stl_path.strip()):
            raise ValueError("stl_path must be a non-empty string when provided.")
    elif op == "fem_prepare":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
        if not str(params.get("object_name", "")).strip():
            raise ValueError("object_name must not be empty.")
        fixed_face = params.get("fixed_face")
        if not isinstance(fixed_face, str) or not fixed_face.strip():
            raise ValueError("fixed_face must be a non-empty string (e.g. 'Face1').")
        load_face = params.get("load_face")
        if not isinstance(load_face, str) or not load_face.strip():
            raise ValueError("load_face must be a non-empty string (e.g. 'Face2').")
        try:
            young_modulus_val = float(params.get("young_modulus"))
        except (TypeError, ValueError):
            raise ValueError("young_modulus must be a finite number.")
        if not math.isfinite(young_modulus_val):
            raise ValueError("young_modulus must be a finite number.")
        if young_modulus_val <= 0:
            raise ValueError("young_modulus must be positive.")
        try:
            poisson_ratio_val = float(params.get("poisson_ratio"))
        except (TypeError, ValueError):
            raise ValueError("poisson_ratio must be a finite number.")
        if not math.isfinite(poisson_ratio_val):
            raise ValueError("poisson_ratio must be a finite number.")
        load_direction = params.get("load_direction")
        if not isinstance(load_direction, str) or not load_direction.strip():
            raise ValueError("load_direction must be a non-empty string.")
        try:
            load_magnitude_val = float(params.get("load_magnitude"))
        except (TypeError, ValueError):
            raise ValueError("load_magnitude must be a finite number.")
        if not math.isfinite(load_magnitude_val):
            raise ValueError("load_magnitude must be a finite number.")
        try:
            mesh_size_val = float(params.get("mesh_size"))
        except (TypeError, ValueError):
            raise ValueError("mesh_size must be a finite number.")
        if not math.isfinite(mesh_size_val):
            raise ValueError("mesh_size must be a finite number.")
        if mesh_size_val <= 0:
            raise ValueError("mesh_size must be positive.")
    elif op == "fem_mesh":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
        mesh_size = params.get("mesh_size")
        if mesh_size is not None:
            try:
                mesh_size_val = float(mesh_size)
            except (TypeError, ValueError):
                raise ValueError("mesh_size must be a finite number.")
            if not math.isfinite(mesh_size_val):
                raise ValueError("mesh_size must be a finite number.")
            if mesh_size_val <= 0:
                raise ValueError("mesh_size must be positive.")
    elif op == "fem_solve":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
    elif op == "thermal_solve":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
    elif op == "fem_inspect":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
    elif op == "piping_calculate":
        keys = ("pipe_length", "internal_diameter", "absolute_roughness", "fluid_density",
                "dynamic_viscosity", "volumetric_flow_rate")
        for k in keys:
            try:
                v = float(params.get(k))
            except (TypeError, ValueError):
                raise ValueError("%s must be a finite number." % k)
            if not math.isfinite(v) or v <= 0:
                raise ValueError("%s must be a positive finite number." % k)
    elif op == "thermal_prepare":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
        if not str(params.get("object_name", "")).strip():
            raise ValueError("object_name must not be empty.")
        if not str(params.get("cold_face", "")).strip():
            raise ValueError("cold_face must not be empty.")
        if not str(params.get("hot_face", "")).strip():
            raise ValueError("hot_face must not be empty.")
        if str(params.get("cold_face", "")).strip() == str(params.get("hot_face", "")).strip():
            raise ValueError("cold_face and hot_face must be distinct.")
        for k in ("cold_temperature", "hot_temperature", "conductivity", "mesh_size"):
            try:
                v = float(params.get(k))
            except (TypeError, ValueError):
                raise ValueError("%s must be a finite number." % k)
            if not math.isfinite(v) or v <= 0:
                raise ValueError("%s must be a positive finite number." % k)
    elif op == "manufacturing_import_stl":
        if not str(params.get("document_id", "")).strip():
            raise ValueError("document_id must not be empty.")
        if not str(params.get("stl_path", "")).strip():
            raise ValueError("stl_path must not be empty.")
        import_name = params.get("import_name")
        if import_name is not None and (not isinstance(import_name, str) or not import_name.strip()):
            raise ValueError("import_name must be a non-empty string when provided.")
    elif op == "component_interface_validate":
        for k in ("document_id_1", "object_name_1", "interface_name_1", "document_id_2", "object_name_2", "interface_name_2"):
            if not str(params.get(k, "")).strip():
                raise ValueError(f"{k} must not be empty.")
    elif op == "standard_part_instantiate":
        if not str(params.get("standard_id", "")).strip():
            raise ValueError("standard_id must not be empty.")
        if not str(params.get("part_number", "")).strip():
            raise ValueError("part_number must not be empty.")
        if not str(params.get("target_document_id", "")).strip():
            raise ValueError("target_document_id must not be empty.")
    elif op == "component_instantiate":
        if not params.get("template_id", "").strip():
            raise ValueError("template_id must not be empty.")
        if not params.get("target_document_id", "").strip():
            raise ValueError("target_document_id must not be empty.")
    elif op in ("component_library_register", "component_library_list", "component_library_lookup"):
        if op == "component_library_register":
            if not params.get("document_id", "").strip():
                raise ValueError("document_id must not be empty.")
            if not params.get("object_name", "").strip():
                raise ValueError("object_name must not be empty.")
            if not params.get("template_id", "").strip():
                raise ValueError("template_id must not be empty.")
        if op == "component_library_lookup":
            if not params.get("template_id", "").strip():
                raise ValueError("template_id must not be empty.")
    elif op in ("expression_set", "expression_inspect"):
        if not params.get("document_id", "").strip():
            raise ValueError("document_id must not be empty.")
        if not params.get("object_name", "").strip():
            raise ValueError("object_name must not be empty.")
        if op == "expression_set":
            if not params.get("property_name", "").strip():
                raise ValueError("property_name must not be empty.")
    elif op in ("spreadsheet_create", "spreadsheet_get_cell", "spreadsheet_set_cell"):
        if not params.get("document_id", "").strip():
            raise ValueError("document_id must not be empty.")
        if op in ("spreadsheet_get_cell", "spreadsheet_set_cell"):
            if not params.get("object_name", "").strip():
                raise ValueError("object_name must not be empty.")
            cell = params.get("cell", "")
            import re as _re
            if not _re.match(r"^[A-Za-z]+[0-9]+$", cell):
                raise ValueError("invalid cell reference '%s'." % cell)
        if op == "spreadsheet_set_cell":
            if params.get("value") is None:
                raise ValueError("value must not be None.")


class DirectBackend:
    def __init__(self, executor: Any) -> None:
        self._executor = executor

    def status(self) -> BackendStatus:
        return BackendStatus(available=None, capabilities=("direct_operations",), detail="Executor configured; availability has not been checked.")

    def execute(self, request: BuildRequest) -> BuildResult:
        op = request.operation
        validate_direct_request(op, request.parameters)
        try:
            result = self._executor.run(op, dict(request.parameters), timeout=request.timeout)
            if isinstance(result, dict) and "ok" in result:
                if not isinstance(result["ok"], bool):
                    raise FreeCadOperationError(
                        f"Bridge returned a non-boolean 'ok': {result!r}", error_type="BridgeError"
                    )
                if result["ok"]:
                    payload = result.get("result", {})
                    result = payload if isinstance(payload, dict) else {"value": payload}
                else:
                    error = result.get("error")
                    if isinstance(error, dict):
                        message = str(error.get("message", "FreeCAD operation failed"))
                        error_type = str(error.get("type", "Error"))
                        req_id = error.get("request_id")
                        stage = error.get("stage")
                        details = error.get("details")
                    else:
                        message = str(error or "FreeCAD operation failed")
                        error_type = "Error"
                        req_id = None
                        stage = None
                        details = None
                    # A top-level envelope error_code is authoritative when the
                    # nested error object omits it (alternate envelope producers).
                    error_code = resolve_error_code(error, result)
                    raise FreeCadOperationError(
                        message,
                        error_type=error_type,
                        error_code=error_code,
                        request_id=req_id,
                        stage=stage,
                        details=details,
                    )
            if not isinstance(result, dict):
                raise FreeCadOperationError(
                    f"Unexpected bridge response format: {result!r}", error_type="BridgeError"
                )
            return BuildResult(ok=True, status="completed", data=result)
        except FreeCadOperationError:
            raise
        except Exception as exc:
            raise FreeCadOperationError(
                f"Bridge operation {op!r} failed: {exc}", error_type=type(exc).__name__
            )
