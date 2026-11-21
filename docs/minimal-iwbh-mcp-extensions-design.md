# Minimal MCP Extensions Design — IWBH Modeling (read-only plan)

**Status:** Investigation and implementation planning only. No source code, contracts, tests, configuration, or roadmap modified. Nothing committed. Nothing implemented yet.

**Objective:** Address three confirmed FreeCAD_MCP capability gaps with the smallest safe MCP extensions:
1. Full Placement / Rotation assignment (translation + rotation).
2. Multi-segment Wire / Spine creation for Sketch-based Pipe.
3. Placement and BoundingBox inspection output.

Plus a saddle-craddle construction confirmation using existing primitives.

---

## Reference: current state (evidence from source)

### A. Placement — existing
- `src/freecad_mcp/freecad_bridge/runner.py:_op_set_placement` (line 1761): sets only `Placement.Base` (x/y/z), **preserves existing Rotation**. Supported types: Box, Cylinder, plain Feature. Returns `x/y/z` only.
- `src/freecad_mcp/tools/modeling.py:SetPlacementParams` (line 1481): `document_id`, `object_name`, `x`, `y`, `z`, `workspace`. No rotation fields.
- `src/freecad_mcp/tools/modeling.py:set_placement_tool` (line 2704): manually checks finite x/y/z, delegates to bridge, returns `ObjectInfo`.
- `src/freecad_mcp/app/direct.py:validate_direct_request` (line 17): no `set_placement` entry (validation is done manually in the tool wrapper).
- FreeCAD convention: `obj.Placement = FreeCAD.Placement(FreeCAD.Vector(x, y, z), rotation)`; `rotation = obj.Placement.Rotation` preserved today.

### B. Wire / Spine — existing
- `src/freecad_mcp/freecad_bridge/runner.py:_op_sketch_additive_pipe` (around line 9414): requires an existing `spine_object_name` holding a non-null Shape with at least one wire/edge; spine stays outside `Body.Group`. Confirms no wire-creation operation exists yet.
- No `create_wire` / `create_spine` operation in `runner.OPERATIONS` (line 15508) or MCP tools.

### C. Inspection — existing
- `src/freecad_mcp/freecad_bridge/runner.py:_op_inspect_object` (line 648): returns `placement_x/y/z` (translation only), `shape_type`, `volume`, `Length/Width/Height/Radius/Diameter`, `material`, `color`, dependency lists. **No rotation, no BoundBox.**
- `src/freecad_mcp/app/inspection.py:ShapeInfo` (line 21): no placement/rotation/bbox fields; fields are optional and unset rather than fabricated.
- `src/freecad_mcp/tools/modeling.py:ObjectInfo` (line 44): no placement/rotation/bbox fields.
- `src/freecad_mcp/tools/modeling.py:inspect_object_tool` (line 2910): maps raw `info` into `ObjectInfo`; drops `placement_x/y/z`.
- Bounding-box pattern already used elsewhere in `runner.py` (e.g. lines 1414, 7886, 8253): `bbox = shape.BoundBox`; `xmin/xmax/ymin/ymax/zmin/zmax` from `XMin/XMax/...`.

### FreeCAD 1.1.4 API conventions (documented, not executed here)
- `FreeCAD.Placement(base: Vector, rotation: Rotation)`.
- `FreeCAD.Rotation(axis: Vector, angle_degrees: float)` — axis-angle.
- `FreeCAD.Rotation(x, y, z, w)` — quaternion.
- `placement.Base` → `Vector` (`.x`, `.y`, `.z`).
- `placement.Rotation.Axis` → `Vector`; `.Angle` → degrees.
- `shape.BoundBox` → `BoundBox` with `XMin/XMax/YMin/YMax/ZMin/ZMax`, `XLength/YLength/ZLength`.
- `Part.makePolygon([Vector, ...], closed=False)` → open/closed Wire from points.
- `Part.makeLine(p1, p2)` → Line segment; `Part.Wire([edge, ...])` → Wire from edges.
- `doc.addObject("Part::Feature", name)` for a standalone wire/spine outside Body.Group.

---

## 1. Exact files and functions that would require changes

### A. Full Placement / Rotation
| File | Function / symbol | Change |
|---|---|---|
| `src/freecad_mcp/tools/modeling.py` | `SetPlacementParams` (line 1481) | Add optional rotation fields: `rotation_axis` (list[float] \| None) + `rotation_angle` (float \| None) OR `rotation_quaternion` (list[float] \| None). |
| `src/freecad_mcp/tools/modeling.py` | `set_placement_tool` (line 2704) | Pass rotation params to bridge; return rotation info in `ObjectInfo` (add fields). |
| `src/freecad_mcp/tools/modeling.py` | `ObjectInfo` (line 44) | Add `placement_x/y/z`, `rotation_quaternion` (list[float]), `rotation_axis` (list[float]), `rotation_angle_deg` (float). |
| `src/freecad_mcp/freecad_bridge/runner.py` | `_op_set_placement` (line 1761) | Accept `rotation_axis`/`rotation_angle` or `rotation_quaternion`; build `FreeCAD.Placement(Vector(x,y,z), rotation)`; validate axis non-zero and angle finite; return rotation output. |
| `src/freecad_mcp/app/direct.py` | `validate_direct_request` (line 17) | Optional: add `set_placement` entry for finite-number + rotation validation (keep parity with manual check). |

### B. Wire / Spine Creation
| File | Function / symbol | Change |
|---|---|---|
| `src/freecad_mcp/tools/modeling.py` | New params class `CreateWireParams` | `document_id`, `wire_name`, `points` (list[{x,y,z}], min 2), `closed` (bool, default False), `workspace`. |
| `src/freecad_mcp/tools/modeling.py` | New tool `create_wire` (`@server.tool`) | Wrapper calling bridge op `create_wire`; returns `WireInfo` (reuse/extend `ObjectInfo`). |
| `src/freecad_mcp/tools/modeling.py` | `register_all` / `_register_tools` (~line 5804) | Register `create_wire` tool. |
| `src/freecad_mcp/freecad_bridge/runner.py` | `OPERATIONS` dict (line 15508) | Add `OP_CREATE_WIRE = "create_wire"` constant + `_op_create_wire` handler + dict entry. |
| `src/freecad_mcp/freecad_bridge/runner.py` | `_op_create_wire` (new) | Build `Part.Wire` from points via `Part.makePolygon`/`Part.makeLine`+`Part.Wire`; `doc.addObject("Part::Feature", wire_name)` outside Body; recompute; atomic save; revision bump. |
| `src/freecad_mcp/app/direct.py` | `validate_direct_request` (line 17) | Add `create_wire` entry: points >= 2, finite coords, closed boolean. |

### C. Placement / BoundingBox Inspection
| File | Function / symbol | Change |
|---|---|---|
| `src/freecad_mcp/freecad_bridge/runner.py` | `_op_inspect_object` (line 648) | Add `rotation_quaternion`, `rotation_axis`, `rotation_angle_deg`, `bounding_box` (xmin/xmax/ymin/ymax/zmin/zmax, x_length/y_length/z_length) to `info` when available; report missing explicitly (omit key / null) rather than fabricate. |
| `src/freecad_mcp/tools/modeling.py` | `ObjectInfo` (line 44) | Add `placement_x/y/z`, `rotation_quaternion`, `rotation_axis`, `rotation_angle_deg`, `bounding_box` (nested Optional[dict] or flat min/max/dim fields). |
| `src/freecad_mcp/tools/modeling.py` | `inspect_object_tool` (line 2910) | Map new raw `info` fields into `ObjectInfo`. |
| `src/freecad_mcp/app/inspection.py` | `ShapeInfo` (line 21) | Optional: add `bounding_box` fields (xmin/xmax/ymin/ymax/zmin/zmax, x_length/y_length/z_length) — keeps contract layer consistent. |

### D. Saddle Construction
No new code. Confirmed constructible from existing primitives + new rotation + existing Boolean Cut (see Section 5).

---

## 2. Proposed MCP input/output schemas

### A. SetPlacement (extended)
**Input** (`SetPlacementParams`):
```json
{
  "document_id": "doc1",
  "object_name": "Box1",
  "x": 10.0,
  "y": 20.0,
  "z": 5.0,
  "rotation_axis": [0, 0, 1],
  "rotation_angle_deg": 45.0,
  "workspace": null
}
```
Rotation is specified EITHER by `rotation_axis` + `rotation_angle_deg` (axis-angle, angle in degrees) OR by `rotation_quaternion` [x, y, z, w]. If omitted, existing Rotation is preserved (current behavior). Mutually exclusive: providing both axis-angle and quaternion → error.

**Output** (`ObjectInfo` extended):
```json
{
  "name": "Box1",
  "type": "Part::Box",
  "placement_x": 10.0,
  "placement_y": 20.0,
  "placement_z": 5.0,
  "rotation_quaternion": [0.0, 0.0, 0.3827, 0.9239],
  "rotation_axis": [0, 0, 1],
  "rotation_angle_deg": 45.0,
  ...
}
```

### B. CreateWire
**Input** (`CreateWireParams`):
```json
{
  "document_id": "doc1",
  "wire_name": "Spine1",
  "points": [
    {"x": 0, "y": 0, "z": 0},
    {"x": 10, "y": 0, "z": 0},
    {"x": 10, "y": 10, "z": 0}
  ],
  "closed": false,
  "workspace": null
}
```

**Output** (`WireInfo`, extends `ObjectInfo`):
```json
{
  "name": "Spine1",
  "type": "Part::Feature",
  "shape_type": "Wire",
  "point_count": 3,
  "is_closed": false,
  "bounding_box": {"xmin": 0, "xmax": 10, "ymin": 0, "ymax": 10, "zmin": 0, "zmax": 0, "x_length": 10, "y_length": 10, "z_length": 0}
}
```

### C. InspectObject (extended)
**Input**: unchanged (`InspectObjectParams`).

**Output** (`ObjectInfo` extended): adds `placement_x/y/z`, `rotation_quaternion`, `rotation_axis`, `rotation_angle_deg`, `bounding_box` (optional; omitted/null when shape unavailable).

---

## 3. Validation and safety requirements

### A. Placement / Rotation
- `x`, `y`, `z` must be present, finite numbers (reject NaN/inf) — reuse existing pattern.
- Rotation axis (if given): list of 3 finite numbers, non-zero vector (reject zero axis). Normalize internally.
- Rotation angle (if axis-angle given): finite number, degrees.
- Quaternion (if given): list of 4 finite numbers; optionally unit-length (validate magnitude ≈ 1, small tolerance).
- Axis-angle and quaternion are mutually exclusive; both present → structured error.
- Object must exist, have `Placement` attribute, have a valid non-null Shape (existing checks retained).
- Supported types retained: Box, Cylinder, plain Feature (sketches and other Part subtypes excluded, as today).
- Document locked exclusively; atomic save; revision bumped on success (existing pattern).
- Failure → `{"ok": False, "op": "set_placement", "error": ...}`; no partial rotation applied (placement set atomically).

### B. Wire / Spine
- `document_id` valid; `wire_name` non-empty, unique in document.
- `points`: list of >= 2 `{x, y, z}` entries; all coordinates finite numbers.
- Consecutive duplicate points rejected (zero-length segment); if `closed`, first != last and last connects to first.
- `closed`: boolean, default False.
- Spine created as standalone `Part::Feature` (not added to any `Body.Group`) — keeps it outside Body, suitable as PartDesign Pipe spine (`spine_object_name` reference).
- Resulting Wire must be valid (`shape.isValid()`); invalid → structured error, no object created.
- Document locked; atomic save; revision bump.

### C. Inspection
- Read-only; no document modification; no lock beyond existing read pattern.
- Placement/BBox reported only when `obj.Placement` / `obj.Shape` readable; otherwise fields omitted/null (explicitly unavailable, never fabricated).
- Rotation quaternion normalized for output; axis-angle derived from `Rotation.Axis`/`.Angle`.

---

## 4. Compatibility considerations

- **Backward compatible:** `set_placement` existing `x/y/z` behavior unchanged when rotation omitted (Rotation preserved). `ObjectInfo` gains optional fields only — existing consumers ignoring unknown fields unaffected.
- **No new tool for inspection:** `inspect_object` input unchanged; output gains optional fields.
- **MCP tool registration:** `create_wire` added to `register_all` in `tools/modeling.py`; no existing tool removed or renamed.
- **`runner.OPERATIONS` allowlist:** `create_wire` added; cross-check test (`tests/test_capability_discovery.py` OP_WITHOUT_TOOL / tool parity) would need the new op wired — noted as a test-side consistency item, not a change here.
- **FreeCAD 1.1.4 dependency:** extensions use only existing `FreeCAD.Placement`, `FreeCAD.Rotation`, `Part.makePolygon`/`Part.makeLine`/`Part.Wire`, `doc.addObject("Part::Feature", ...)` — all available in 1.1.4 per current runner usage patterns.
- **GUI/Workbench:** out of scope; no GUI changes (M17 GUI deferred per project constraints).

---

## 5. Saddle construction confirmation (gap D)

**Confirmed: Yes.** A saddle cradle (a cradle that holds a horizontal cylinder/pipe) can be built using only existing operations plus the new rotation support:

1. `create_box` — the cradle base/support block.
2. `create_cylinder` — the pipe to be cradled (horizontal axis).
3. `set_placement` (new rotation) — orient the cylinder horizontally (rotate about X or Y by 90°) and position it so it intersects the box top face where the cradle seat should be.
4. `boolean_cut` — subtract the cylinder from the box, leaving a semi-circular saddle seat in the box top.

**Why no Loft/Revolution needed:** The saddle seat is the boolean difference of a box and a horizontally-oriented cylinder intersecting the top face. This yields a valid cradle using cut only. Revolution/Loft would be alternate approaches but are not required; per constraints, do not propose them unless the Boolean approach is proven insufficient — it is not.

**Validation:** After boolean cut, `inspect_object` (extended with bounding box + rotation) confirms the resulting solid's placement and extent; `validate_document` confirms a single valid solid.

---

## 6. Minimal focused test cases (planned, not run)

### A. Placement / Rotation
1. `test_set_placement_rotation_axis_angle`: create Box, apply rotation about Z by 45°, inspect → `rotation_angle_deg` ≈ 45, `rotation_axis` ≈ [0,0,1], placement preserved.
2. `test_set_placement_rotation_quaternion`: apply quaternion, inspect → `rotation_quaternion` round-trips.
3. `test_set_placement_rotation_preserves_when_omitted`: call with x/y/z only → Rotation unchanged from before.
4. `test_set_placement_rejects_zero_axis`: `rotation_axis=[0,0,0]` → structured error.
5. `test_set_placement_rejects_both_rotation_forms`: axis-angle + quaternion → structured error.
6. `test_set_placement_rejects_nan`: x=NaN → structured error.

### B. Wire / Spine
1. `test_create_wire_open`: 3 points, closed=False → `shape_type`=="Wire", `point_count`==3, `is_closed`==False, valid shape.
2. `test_create_wire_closed`: 4 points forming loop, closed=True → `is_closed`==True.
3. `test_create_wire_rejects_one_point`: points length 1 → structured error.
4. `test_create_wire_rejects_duplicate_consecutive`: two identical points → structured error.
5. `test_create_wire_outside_body`: wire not in any Body.Group (suitable as Pipe spine) — confirmed via hierarchy inspection.

### C. Inspection
1. `test_inspect_placement_and_bbox_box`: create Box at known placement → `placement_x/y/z` match, `bounding_box` min/max match dimensions.
2. `test_inspect_rotation_after_set_placement`: set rotation, inspect → rotation fields present and correct.
3. `test_inspect_no_shape_object`: sketch/origin object → placement/bbox fields omitted/null, `has_shape` False, no fabricated values.

### D. Saddle
1. `test_saddle_cradle_box_cylinder_cut`: box + rotated cylinder + boolean_cut → single valid solid, bounding box reflects cradle, cylinder seat visible.

**Recommended implementation order:**
1. C (Inspection placement/bbox) — read-only, lowest risk, enables verification of A and B.
2. A (Full Placement/Rotation) — extends existing `set_placement`; smallest safe change.
3. B (Wire/Spine) — new op; depends on FreeCAD wire API; verified by Pipe suitability.
4. D (Saddle) — confirmation build using A + existing primitives + boolean cut (no new code).
