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

## 7. Completed IWBH CAD Milestones

### Milestone J.2 — ExpansionTank Hollow Geometry (COMPLETED)

**Record type:** CAD model state documentation (read-only with respect to the FreeCAD document).
**CAD document:** `freecad-mcp-workspace/iwbh_v01.fcstd`
**Document revision:** 206
**Object count:** 31 (all valid)
**Modified object:** `ExpansionTank` → `ExpansionTank_hollow` (original deleted; cutting tool deleted after operation)

#### Construction
- Method: boolean cut — outer Part::Cylinder minus internal cutting cylinder (deleted after cut)
- External OD: 457.2 mm (drawing-specified)
- Overall height: 914.4 mm (drawing-specified)
- Placement: (1500, 800, -457.2) mm (provisional assumption)
- Axis: global +Z (provisional assumption)
- Bounding box: X[1271.4, 1728.6], Y[571.4, 1028.6], Z[-457.2, 457.2] mm
- Shape: single valid Solid (Part::Feature)
- Shell material volume: 6,275,808 mm³

#### Internal Geometry — Capacity-Derived Modeling Assumptions (NOT drawing-specified)
The drawing specifies OD 457.2 mm, length 914.4 mm, capacity 38 US gallons. It does NOT specify wall thickness, end-cap thickness, internal diameter, or internal cavity height.
- Uniform wall/end thickness: 3.875 mm (capacity-derived modeling assumption)
- Internal radius: 224.725 mm
- Internal diameter: 449.45 mm
- Internal height: 906.65 mm
- Internal cavity: genuinely enclosed, both end walls closed
- Actual internal capacity: 143,844,187 mm³
- Target capacity: 143,845,647.8 mm³ (38 US gallons)
- Capacity error: −1,461 mm³ (−0.001%)
- Modeling assumption: full internal geometric cavity volume equals stated capacity

#### Validation
- Shape validity: single valid solid (is_valid=true)
- Save/reopen validation: 6/6 checks passed, 31/31 objects preserved
- Hollow geometry, volume, placement, bounding box preserved after reopen
- No collisions with MainVessel, FireTube, Stack, StackSaddleBase, StackBraceAngle, Saddle_1, Saddle_2, BurnerAssembly, ProcessCoil
- No other objects modified

### Prior IWBH CAD Milestones (completed, same document)

| Milestone | Summary | Revision | Objects |
|-----------|---------|----------|---------|
| F | Stack geometry correction (OD 273.05 mm, L 4572 mm, height→4572 mm) | 152→155 | 29 |
| F.2 | Stack provisional relocation near Firetube End | 157 | 29 |
| F.3 | StackSaddleBase contoured saddle base | 169 | 30 |
| G | StackBraceAngle diagonal brace | 173 | 31 |
| H | Saddle_1 and Saddle_2 curved saddle supports | 196 | 31 |
| I | BurnerAssembly repositioned at Firetube End | 199 | 31 |
| J | ExpansionTank moved outside vessel (Y=800) | 201 | 31 |
| J.2 | ExpansionTank hollow geometry (38 gal capacity) | 206 | 31 |
| K | Burner–FireTube interface (300mm opening, hollow FireTube, burner repositioned) | 227 | 31 |
| K.2 | Burner–FireTube interface correction (external burner, 302mm opening, BurnerThroat tube) | 241 | 32 |

---

### Milestone K — Burner–FireTube Reference Interface (COMPLETED)

**Record type:** CAD model state documentation (read-only with respect to the FreeCAD document).
**CAD document:** `freecad-mcp-workspace/iwbh_v01.fcstd`
**Document revision:** 227
**Object count:** 31 (all valid)
**Modified objects:** `EndCap_Bottom` → `EndCap_Bottom_1`, `FireTube` → `FireTube_1`, `BurnerAssembly` repositioned
**Cutting tools deleted after use:** `EndCapOpeningTool`, `FireTubeHollowTool`

#### End-Cap Opening
- **Assumption (not drawing-specified):** 300 mm diameter circular opening through EndCap_Bottom
- Opening axis: global X, center Y=0, Z=0 (concentric with vessel longitudinal axis)
- Cutting tool: cylinder radius 150 mm, height 24 mm, spanning end cap thickness (12 mm) with 6 mm overrun each side
- Method: boolean cut EndCap_Bottom − cutting tool
- Result volume: 7,442,062.5 mm³ (reduced from 7,880,314.7 mm³ solid)
- Object renamed: `EndCap_Bottom_1` (no rename tool available; original deleted)

#### FireTube Hollow Conversion
- **Assumptions (not drawing-specified):** inner radius 140 mm, wall thickness 10 mm, open ends
- Outer radius preserved: 150 mm (OD 300 mm)
- Cutting tool: cylinder radius 140 mm, height 3450 mm (25 mm overrun each end), axis X
- Method: boolean cut FireTube − cutting tool
- Result volume: 30,976,103.6 mm³ (hollow tube material volume)
- Both ends open, continuous bore
- Object renamed: `FireTube_1` (no rename tool available; original deleted)

#### BurnerAssembly Repositioning
- Dimensions preserved: 500 × 400 × 400 mm, volume 80,000,000 mm³
- Y/Z placement preserved: (-2200, -200, -200) mm
- X placement changed: -2328.8 → -2200 mm (inward face moved from X=-1828.8 to X=-1700)
- Inward face now meets FireTube start plane (X=-1700) without axial gap
- No burner throat, flange, collar, weld, or other unsupported details added

#### Interface Summary
- BurnerAssembly inward face: X=-1700 mm
- FireTube start plane: X=-1700 mm
- End-cap opening center: Y=0, Z=0, axis X
- Opening coaxial with FireTube axis
- Burner box does not penetrate vessel interior (stops at end cap opening plane)

#### Validation
- All 31 objects valid (document validation)
- Save/reopen validation: 6/6 checks passed, 31/31 objects preserved
- Hollow FireTube, opened end cap, and repositioned burner all survived reopen
- No collisions between FireTube, end cap material, BurnerAssembly, or MainVessel
- MainVessel, EndCap_Top, and all other objects unchanged

#### Modeling Assumptions (NOT drawing-defined)
- 300 mm opening diameter
- 140 mm FireTube inner radius / 10 mm wall thickness
- Burner face at X=-1700 (touching FireTube start plane)
- End cap penetration permitted for opening creation
- Object names carry `_1` suffix due to no rename operation available

### Milestone K.2 — Burner–FireTube Interface Correction (COMPLETED)

**Record type:** CAD model state documentation (read-only with respect to the FreeCAD document).
**CAD document:** `freecad-mcp-workspace/iwbh_v01.fcstd`
**Document revision:** 241
**Object count:** 32 (all valid)
**Modified objects:** `BurnerAssembly` (restored to original placement), `EndCap_Bottom_1` → `EndCap_Bottom_1_1` (opening enlarged)
**New object:** `BurnerThroat` (hollow cylindrical tube)
**Cutting tools deleted after use:** `EndCapOpening302Tool`, `BurnerThroat_outer`, `BurnerThroat_hollow_tool`

#### Issue Corrected (from Milestone K.1)

**Finding:** BurnerAssembly box (400×400mm Y-Z cross-section) intersected EndCap_Bottom_1 solid material because the 300mm opening radius (150mm) was smaller than the box half-extent (200mm). Estimated solid overlap: ~1.07 million mm³.

**Correction:** Restored BurnerAssembly to entirely external position (face at X=-1828.8) and introduced hollow BurnerThroat tube passing through enlarged end-cap opening to FireTube_1.

#### BurnerAssembly Restoration
- Dimensions preserved: 500 × 400 × 400 mm, volume 80,000,000 mm³
- Placement restored: (-2328.8, -200, -200) mm
- Inward face: X=-1828.8 mm (end cap outer plane)
- **Entirely outside vessel — zero intersection with EndCap_Bottom_1_1**

#### End-Cap Opening Enlargement
- **Assumption (not drawing-specified):** 302 mm diameter circular opening (increased from 300mm)
- Opening axis: global X, center Y=0, Z=0 (concentric with vessel longitudinal axis)
- Cutting tool: cylinder radius 151 mm, height 24 mm, spanning end cap thickness (12 mm) with 6mm overrun each side
- Method: boolean cut EndCap_Bottom_1 − cutting tool
- Result volume: 7,436,199.7 mm³ (reduced from 7,442,062.5 mm³ with 300mm opening)
- Object: `EndCap_Bottom_1_1` (no rename tool available; intermediate deleted)

#### BurnerThroat — New Hollow Tube
- **Assumptions (not drawing-specified):** OD 300mm, ID 280mm, wall thickness 10mm, open ends
- Outer radius: 150mm, Inner radius: 140mm
- Length: 128.8mm
- Axis: global X
- Placement: X[-1828.8, -1700.0], Y=0, Z=0
- Volume: 1,173,447.7 mm³ (hollow shell material)
- Both ends open, continuous 280mm bore
- Matches FireTube_1 OD/ID exactly
- Coaxial with FireTube_1 axis

#### Interface Summary
| Interface | Position | Clearance |
|-----------|----------|-----------|
| BurnerAssembly inward face | X=-1828.8 mm | Contacts end cap outer face |
| End-cap opening | X[-1828.8, -1816.8], diameter 302mm | 1mm radial clearance around 300mm throat OD |
| BurnerThroat | X[-1828.8, -1700], OD 300mm / ID 280mm | Passes through opening, meets FireTube_1 at X=-1700 |
| FireTube_1 | X[-1700, +1700], OD 300mm / ID 280mm | Coaxial bore continuation |

BurnerThroat and FireTube_1 remain separate objects (not fused). Their bores are coaxial with matching 280mm ID at the X=-1700 interface plane.

#### Validation
- All 32 objects valid (document validation)
- Save/reopen validation: 6/6 checks passed, 32/32 objects preserved
- BurnerThroat, opened end cap, restored burner all survived reopen
- BurnerAssembly: zero intersection with EndCap_Bottom_1_1
- BurnerThroat: no unintended intersection with MainVessel or end cap material
- MainVessel, EndCap_Top, FireTube_1, and all other objects unchanged

#### Modeling Assumptions (NOT drawing-defined)
- 302 mm opening diameter (300mm throat OD + 1mm clearance)
- 140mm FireTube inner radius / 10mm wall thickness (throat matches FireTube)
- Burner face at X=-1828.8 (external to vessel)
- Throat length 128.8mm spanning end cap to FireTube start
- End cap penetration permitted for opening creation
- Object names carry `_1` suffix due to no rename operation available
- BurnerThroat is a new separate object (count increased from 31 to 32)

### Milestone M — Main Vessel Nozzle and Opening Investigation — Evidence Correction

**Record type:** CAD model state documentation — evidence correction (read-only with respect to the FreeCAD document).
**CAD document:** `freecad-mcp-workspace/iwbh_v01.fcstd`
**Document revision:** 241
**Object count:** 32

This section corrects Milestone M's earlier finding that no drawing-confirmed Main Vessel interfaces exist.

#### Drawing-Confirmed Facts (nozzle legend / P&ID)

| Designation | Purpose | Size / Flange Rating | Side | Drawing Source |
|-------------|---------|---------------------|------|----------------|
| A | Coil Connection (Inlet) | 3"-600# RF Flange | FAR SIDE | Original drawing nozzle legend |
| B | Coil Connection (Outlet) | 3"-600# RF Flange | NEAR SIDE | Original drawing nozzle legend |

The P&ID identifies the process coil inlet and outlet connections as 3"-600# RF flanged connections.

#### Standard-Derived Dimensions (NOT drawing-specified)

| Parameter | Value | Basis |
|-----------|-------|-------|
| NPS 3 Schedule 40 pipe OD | 88.9 mm | Standard pipe dimension (ASME B36.10M) |
| NPS 3 Schedule 40 pipe wall thickness | 5.49 mm | Standard pipe dimension (ASME B36.10M) |
| NPS 3 Schedule 40 pipe ID | 77.92 mm | Calculated from OD and wall thickness |

These standard dimensions match the current ProcessInlet/ProcessOutlet OD (88.9mm) and ID (77.92mm).

#### Provisional CAD Assumptions (NOT drawing-confirmed)

| Parameter | Value | Status |
|-----------|-------|--------|
| ProcessInlet placement | (1384.4, +240, +250) mm, axis +X | Provisional modeling placement — not independently dimensioned by drawing |
| ProcessOutlet placement | (1384.4, -240, +250) mm, axis +X | Provisional modeling placement — not independently dimensioned by drawing |
| +Y = FAR SIDE, -Y = NEAR SIDE | Modeling convention | NOT independently dimensioned coordinate system from drawing |
| 302 mm firetube opening diameter | Modeling assumption (Milestone K.2) | NOT drawing-confirmed |
| BurnerThroat OD 300mm / ID 280mm | Modeling assumption (Milestone K.2) | NOT drawing-confirmed |

#### FAR/NEAR Mapping vs CAD Placement

The drawing designates A=Inlet=FAR SIDE and B=Outlet=NEAR SIDE.
- Current CAD: ProcessInlet at Y=+240, ProcessOutlet at Y=-240.
- Under the modeling convention +Y=FAR, -Y=NEAR, this matches the drawing designation.
- **However:** The drawing does not independently confirm the +Y=FAR mapping, nor the Y=±240 coordinate values, nor the Z=+250 elevation. These remain provisional.

#### Mismatch Between Corrected Evidence and Current CAD Geometry

| Aspect | Drawing Evidence | Current CAD | Discrepancy |
|--------|-----------------|-------------|-------------|
| Nozzle A designation | Inlet, FAR side | ProcessInlet at Y=+240 | Matches only if +Y=FAR convention accepted |
| Nozzle B designation | Outlet, NEAR side | ProcessOutlet at Y=-240 | Matches only if -Y=NEAR convention accepted |
| Nozzle size | 3"-600# RF flange | OD 88.9mm / ID 77.92mm | Matches NPS 3 Sch 40 standard; flange rating not modeled |
| Nozzle position | Not dimensioned | X=1384.4, Y=±240, Z=+250 | No drawing confirmation of coordinates |
| Nozzle orientation | Not dimensioned | Axis +X | No drawing confirmation |

#### Features Not Added (intentionally)

- No flange geometry modeled (bolt pattern, neck length, weld details, nozzle elevation)
- No additional vessel nozzles (vent, drain, fill, level, temperature, pressure)
- No expansion tank connection nozzle
- EndCap_Top has no opening modeled

#### Modeling Assumptions (NOT drawing-defined)

- 302 mm end-cap opening diameter
- BurnerThroat OD 300mm / ID 280mm
- All object names carry `_1` suffix due to no rename operation available
- BurnerThroat is a new separate object (count increased from 31 to 32)


### Milestone N — Process Coil Flange Interfaces

**Record type:** CAD model state documentation (read-only with respect to the FreeCAD document, except the two new flange objects added).
**CAD document:** `freecad-mcp-workspace/iwbh_v01.fcstd`
**Document revision:** 253 (was 241 before Milestone N)
**Object count:** 34 (was 32 before Milestone N; +2 flange objects)
**New objects:** `ProcessInletFlange_A`, `ProcessOutletFlange_B`
**Modified objects:** none (ProcessInlet, ProcessOutlet, ProcessCoilCenterline, ProcessCoilTube, MainVessel, FireTube, BurnerThroat, and all other objects unchanged)
**Cutting tools:** temporary boolean cut tools created and deleted after use; no cutting tools remain in the document.

#### Drawing-Confirmed Facts (nozzle legend / P&ID)

| Designation | Purpose | Size / Flange Rating | Side | Drawing Source |
|-------------|---------|---------------------|------|----------------|
| A | Coil Connection (Inlet) | 3"-600# RF Flange | FAR SIDE | Original drawing nozzle legend |
| B | Coil Connection (Outlet) | 3"-600# RF Flange | NEAR SIDE | Original drawing nozzle legend |

The P&ID identifies the process coil inlet and outlet connections as 3"-600# RF flanged connections. This milestone models the flange interface for each connection.

#### Standard-Derived Dimensions (NOT drawing-specified)

No flange-specific dimensions (flange OD, thickness, raised face, bolt circle, bolt-hole count) are verified from a flange standard in the available project data. The drawing does not provide them.

The only standard-derived dimensions are the connector bore dimensions carried over from Milestone M:
| Parameter | Value | Basis |
|-----------|-------|-------|
| NPS 3 Schedule 40 pipe OD | 88.9 mm | Standard pipe dimension (ASME B36.10M) |
| NPS 3 Schedule 40 pipe wall thickness | 5.49 mm | Standard pipe dimension (ASME B36.10M) |
| NPS 3 Schedule 40 pipe ID / connector bore | 77.92 mm | Calculated from OD and wall thickness |

The flange bore is set to 77.92 mm so it stays open and coaxial with the ProcessInlet/ProcessOutlet bore.

#### Simplified Flange Geometry (provisional modeling assumption)

Because no flange-standard dimensions are verified in project data, a simplified annular (ring) flange is used. It is explicitly provisional and NOT drawing-confirmed:

| Parameter | Value | Evidence classification |
|-----------|-------|------------------------|
| Flange type | Simplified annular ring, flat face | Provisional modeling assumption |
| Flange outer diameter | 190.0 mm | Provisional modeling assumption (no raised face modeled) |
| Flange thickness | 30.0 mm | Provisional modeling assumption |
| Flange bore ID | 77.92 mm | Matches connector bore (standard-derived NPS 3 Sch 40 ID) |
| Raised face | Not modeled | Not modeled — drawing-confirmed raised-face dimensions are unavailable |
| Bolt holes | Not modeled | Not modeled — bolt-hole dimensions/count are not drawing-confirmed |
| Flange axis | Global +X | Coaxial with connector (connector placement provisional) |
| Flange position | Connector free-end face at X=1534.4 mm, extending +X to X=1564.4 mm | Provisional (matches connector free end; connector placement provisional) |

Construction: each flange is built as an outer cylinder (Ø190 × 30) with a coaxial bore cylinder (Ø77.92) removed via boolean cut, producing a single annular-ring solid. Temporary boolean cut objects are deleted after use; only the flange ring remains. Flanges are placed at the connector free-end face (X=1534.4) so the flange base face mates the connector end face face-to-face with no gap, and the flange extends +X away from the connector.

#### Object Definitions

| Object | Designation | Function | Placement (X, Y, Z) | Rotation | Bore | OD × Thickness |
|--------|-------------|----------|---------------------|----------|------|----------------|
| `ProcessInletFlange_A` | A | Process coil inlet flange | (1534.4, +240, +250) mm | 90° about +Y (axis +X) | Ø77.92 mm | Ø190 × 30 mm |
| `ProcessOutletFlange_B` | B | Process coil outlet flange | (1534.4, -240, +250) mm | 90° about +Y (axis +X) | Ø77.92 mm | Ø190 × 30 mm |

`ProcessInletFlange_A` corresponds to drawing designation A (Inlet, FAR side, +Y). `ProcessOutletFlange_B` corresponds to drawing designation B (Outlet, NEAR side, -Y). The two interfaces remain separate objects; they are not fused to each other or to the process coil assembly.

#### Validation

| Check | Result |
|-------|--------|
| Shape valid (each flange) | `is_valid=true`, exactly one Solid each |
| Through-bore open and coaxial | Bore ID 77.92 mm coaxial with connector bore (centre Y=±240, Z=250 mm) |
| Flange contacts connector | Flange base face at X=1534.4 mm mates connector free-end face at X=1534.4 mm, face-to-face, no gap |
| No unintended collision | Flange bore clears ProcessCoilTube/CoilRun_4 (Ø76.2) by 0.86 mm radial; MainVessel, FireTube, BurnerThroat, and all other objects unchanged |
| Document validation | `validate_document`: all_valid=true, 34 objects |
| Save/reopen persistence | `validate_reopen`: 6/6 checks passed, 34/34 objects preserved |

#### Modeling Assumptions (NOT drawing-defined)

- Flange OD 190.0 mm and thickness 30.0 mm are provisional simplified geometry; no flange-standard dimensions verified in project data.
- Raised face, bolt pattern, neck length, weld details, material, and flange rating are not modeled; none are drawing-confirmed.
- Flange position at the connector free end (X=1534.4) relies on the provisional ProcessInlet/ProcessOutlet placement (X=1384.4 start, axis +X, length 150 mm).
- +Y=FAR / -Y=NEAR mapping is a modeling convention, not independently dimensioned by the drawing.
- CoilRun_4 passes through the flange bore with 0.86 mm radial clearance; this is a consequence of the existing coil/connector geometry, not a flange design intent.

#### Features Not Added (intentionally)

- No bolt holes (dimensions/count not drawing-confirmed).
- No raised face (dimensions not drawing-confirmed).
- No weld neck, neck length, or weld details.
- No fusion of flanges to the coil or to each other.
- No additional vessel nozzles.

---

## 6. Minimal focused test cases (planned, not run)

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

---

## 8. IWBH Reference Model — Design Basis and Assumptions Register

**Purpose:** Consolidate established IWBH reference-model facts, verified geometry, drawing-derived
information, standard-derived dimensions, and modeling assumptions into a single reference section to
support an explicit freeze decision for the current CAD document
`freecad-mcp-workspace/iwbh_v01.fcstd` at **revision 253, 34 objects**.

**Document status:** Documentation-only. No CAD, source code, test, roadmap, or project memory
changes. Historical milestone records (Sections 5–7) are preserved unchanged.

---

### 8.1 Drawing-Confirmed Facts

The following facts are established from the supplied engineering drawing and P&ID. They are treated
as drawing-defined and are not derived from modeling assumptions.

| Item | Value | Source |
|---|---|---|
| Main vessel model | H-1000 | Engineering drawing |
| Main vessel OD | 914.4 mm | Engineering drawing |
| Main vessel overall length | 3657.6 mm | Engineering drawing |
| Insulation thickness | 38.1 mm | Engineering drawing |
| Expansion reservoir OD | 457.2 mm | Engineering drawing |
| Expansion reservoir length | 914.4 mm | Engineering drawing |
| Expansion reservoir nominal capacity | 38 US gallons | Engineering drawing |
| Process coil material specification | ASTM A106-B / SA106-B | Engineering drawing |
| Process coil configuration | One path, eight passes | Engineering drawing |
| Process coil heat-transfer area | 78.3 ft² | Engineering drawing |
| Process coil design pressure | 1000 psig | Engineering drawing |
| Process coil hydrostatic test pressure | 1500 psig | Engineering drawing |
| Stack OD | 273.05 mm | Engineering drawing |
| Stack length | 4572 mm | Engineering drawing |
| Nozzle A | Coil Inlet, 3"-600# RF, FAR SIDE | Drawing nozzle legend / P&ID |
| Nozzle B | Coil Outlet, 3"-600# RF, NEAR SIDE | Drawing nozzle legend / P&ID |
| Customer net fill capacity | 468 US gallons | Engineering drawing — capacity up to the marked net fill line only, **not** the vessel's total internal capacity |

**Note on net fill capacity:** The 468 US gallon value is the customer net fill capacity measured up to the
marked net fill line on the drawing. It is explicitly **not** the vessel's total internal capacity. Per
project constraint `h1000_no_derived_fill_elevation`, no exact fill elevation is derived from this value
unless vessel geometry and a geometrically valid fill-volume calculation uniquely establish it.

---

### 8.2 Standard-Derived Facts

The following dimensions are derived from recognized pipe standards (ASME B36.10M), not explicitly
called out on the drawing. They are classified as STANDARD-DERIVED and are distinct from drawing-explicit
dimensions in Section 8.1.

| Parameter | Value | Basis |
|---|---|---|
| NPS 3 Schedule 40 pipe OD | 88.9 mm | ASME B36.10M standard pipe dimension |
| NPS 3 Schedule 40 pipe wall thickness | 5.49 mm | ASME B36.10M standard pipe dimension |
| NPS 3 Schedule 40 pipe ID | 77.92 mm | Calculated from OD and wall thickness |

These standard-derived dimensions match the current ProcessCoilTube (OD 88.9 mm, ID 77.92 mm) and the
ProcessInlet/ProcessOutlet connectors (OD 88.9 mm, ID 77.92 mm).

---

### 8.3 Verified Current CAD Geometry

The following geometry and relationships have been verified through read-only MCP inspection of the
current document (revision 253, 34 objects). Geometric validity confirms the model is structurally
well-formed; it does **not** imply manufacturing, thermal, hydraulic, pressure-vessel code, structural,
or fabrication suitability.

| Item | Verified value / relationship | Verification method |
|---|---|---|
| Document revision / object count | Revision 253, 34 objects | `list_objects`, `validate_document` |
| All physical objects valid | `all_valid=true`, every solid is exactly one valid Solid | `validate_document` |
| Persistence | `validate_reopen`: 6/6 checks passed, 34/34 objects preserved | `validate_reopen` |
| Main vessel axis / convention | Longitudinal axis global X, centered at origin, Coil End at +X, Firetube End at −X | Established model convention |
| FireTube_1 | OD 300 mm, ID 280 mm, length 3400 mm, X[−1700, 1700] | `inspect_object` |
| BurnerThroat | OD 300 mm, ID 280 mm, length 128.8 mm, X[−1828.8, −1700] | `inspect_object` |
| Firetube-end endcap opening | Ø302 mm opening through EndCap_Bottom_1_1 | Milestone K.2 records |
| ProcessCoilTube | One valid hollow solid, OD 88.9 mm, ID 77.92 mm, wall 5.49 mm | `inspect_object`, face topology |
| Process coil passes / bends | Eight straight passes, seven return bends, one continuous bore | Centerline: 15 edges, 16 vertices |
| Coil terminal ends | Open annular ends (not capped), tangent −X at both terminals | `topology_inspection` terminal vertices |
| Coil terminal coordinates | Inlet (1384.4, +240, +250), Outlet (1384.4, −240, +250) | Verified terminal vertices |
| Coil-to-connector interface | Coaxial, coplanar terminal planes at X=1384.4, zero axial gap | Terminal vertex vs connector placement |
| Connector bores | ID 77.92 mm, OD 88.9 mm, matching coil bore exactly | `inspect_object` |
| Connector-to-flange contact | Face-to-face at X=1534.4, zero axial gap, coaxial bores | Flange placement/bbox vs connector |
| ProcessInletFlange_A | Ø190 × 30 mm, bore ID 77.92 mm, placement (1534.4, +240, +250), designation A | Milestone N records |
| ProcessOutletFlange_B | Ø190 × 30 mm, bore ID 77.92 mm, placement (1534.4, −240, +250), designation B | Milestone N records |
| ExpansionTank_hollow | OD 457.2 mm, length 914.4 mm, internal volume ~38 US gallons | `inspect_object`, Milestone J.2 |
| Process coil flow path | Open and continuous at both inlet (A) and outlet (B), bore communicates with connector bore | Milestone Q |
| Coil run segments | CoilRun_1–8 (8 straight segments, radius 38.1 mm) | `list_objects` |
| Saddle supports | SaddleCradle ×8, Saddle_1, Saddle_2 present | `list_objects` |
| BurnerAssembly | Simplified 500×400×400 mm box placeholder | `inspect_object` |
| Stack / saddle / brace | Stack, StackSaddleBase, StackBraceAngle present | `list_objects` |

---

### 8.4 Assumptions Register

The following items are modeling assumptions or intentional simplifications used in the current CAD
model. They are **not** drawing-confirmed unless explicitly classified as such. Different properties of
the same item may carry different classifications and are split into separate rows where necessary.

| # | Item | Current model value / choice | Classification | Drawing evidence | Impact / limitation |
|---|---|---|---|---|---|
| 1 | Main vessel shell thickness | ~12 mm | MODELING ASSUMPTION | Not drawing-specified | Affects internal capacity and wall representation; not fabrication-ready |
| 2 | Endcap thickness | ~12 mm | MODELING ASSUMPTION | Not drawing-specified | Affects endcap representation and opening clearances |
| 3 | FireTube OD / ID | 300 mm / 280 mm | STANDARD-DERIVED / MODELING ASSUMPTION | Matches BurnerThroat; not all drawing-confirmed | OD/ID consistent with throat; exact drawing confirmation lacking |
| 4 | FireTube length | 3400 mm | MODELING ASSUMPTION | Not drawing-specified | Affects firetube representation |
| 5 | BurnerThroat OD / ID | 300 mm / 280 mm | MODELING ASSUMPTION | Matches FireTube; not drawing-confirmed | Consistent with FireTube; not independently dimensioned |
| 6 | BurnerThroat length | 128.8 mm | MODELING ASSUMPTION | Spans endcap to FireTube start; not drawing-specified | Affects throat representation |
| 7 | Endcap opening diameter | Ø302 mm | MODELING ASSUMPTION | 300 mm throat OD + 1 mm clearance; not drawing-confirmed | Affects burner-to-firetube interface clearance |
| 8 | BurnerAssembly | 500×400×400 mm box placeholder | INTENTIONAL SIMPLIFICATION | Not drawing-defined | Burner internals and detailed interfaces outside scope |
| 9 | Process connector coordinates | Inlet (1384.4, +240, +250), Outlet (1384.4, −240, +250), axis +X | MODELING ASSUMPTION | Provisional placement; not drawing-dimensioned | Affects nozzle location and FAR/NEAR mapping |
| 10 | Global +Y = FAR / −Y = NEAR mapping | Modeling convention | MODELING ASSUMPTION | Not independently dimensioned by drawing | Affects which physical side is FAR vs NEAR |
| 11 | Process flange OD | 190 mm | MODELING ASSUMPTION | Provisional simplified geometry; not drawing-dimensioned | Not a complete 3"-600# RF flange representation |
| 12 | Process flange thickness | 30 mm | MODELING ASSUMPTION | Provisional simplified geometry; not drawing-dimensioned | Not a complete 3"-600# RF flange representation |
| 13 | Flange raised face | Not modeled | INTENTIONAL SIMPLIFICATION | Raised-face dimensions not drawing-confirmed | Flange is flat-faced simplification |
| 14 | Flange bolt pattern | Not modeled | INTENTIONAL SIMPLIFICATION | Bolt-hole dimensions/count not drawing-confirmed | No bolt holes represented |
| 15 | Flange neck / weld details | Not modeled | INTENTIONAL SIMPLIFICATION | Not drawing-confirmed | No neck or weld geometry |
| 16 | Expansion tank internal wall / end thickness | Not explicitly set (capacity-derived ~3.875 mm) | MODELING ASSUMPTION | Capacity-derived; not drawing-specified | Affects internal volume accuracy |
| 17 | Expansion tank placement / orientation | Y=800 offset from vessel axis, axis +Z | MODELING ASSUMPTION | Provisional; not drawing-specified | Affects tank location relative to vessel |
| 18 | Expansion tank interfaces / supports | None modeled | NOT SPECIFIED | No nozzles, vents, drains, or connecting pipes in drawing evidence | Tank interfaces not established |
| 19 | Stack exact station / placement | Near firetube end; exact coordinates provisional | MODELING ASSUMPTION | Location approximate; not drawing-dimensioned | Affects stack position |
| 20 | Stack saddle and brace | Dimensions and attachments provisional | MODELING ASSUMPTION | Not drawing-specified | Affects stack support representation |
| 21 | Main vessel saddle dimensions / positions | Saddle_1, Saddle_2 simplified curved supports | MODELING ASSUMPTION | Dimensions/positions not drawing-specified | Affects vessel support representation |
| 22 | Process coil pass spacing / centerline coordinates | As modeled in ProcessCoilCenterline | PARTIALLY VERIFIED | Terminal coordinates verified; intermediate spacing not independently dimensioned | Intermediate coil geometry follows centerline wire |
| 23 | Process coil bend radii | As swept from centerline wire | NOT INDEPENDENTLY VERIFIED | Bend radii not drawing-dimensioned in extracted data | Bend geometry follows swept wire |
| 24 | Connector length | 150 mm | MODELING ASSUMPTION | Provisional; not drawing-dimensioned | Affects connector representation |

**Classification key:**
- **DRAWING-CONFIRMED:** Established from the engineering drawing or P&ID.
- **STANDARD-DERIVED:** Derived from a recognized standard (e.g., ASME B36.10M), not drawing-explicit.
- **MODELING ASSUMPTION:** A value chosen for the CAD model that is not drawing-confirmed.
- **INTENTIONAL SIMPLIFICATION:** A deliberate simplification (e.g., placeholder box, omitted feature).
- **NOT SPECIFIED:** The drawing does not address this item; no value established.
- **NOT VERIFIED:** The item could not be confirmed with available inspection operations.

---

### 8.5 Scope and Limitations

The following limitations apply to the current IWBH reference model:

1. **Reference/test model, not manufacturing-ready.** The CAD model is an engineering reference and test
   model. Geometric validity does not imply manufacturing readiness, pressure-vessel code compliance,
   structural adequacy, or fabrication suitability.

2. **BurnerAssembly placeholder.** The burner is intentionally represented by a simplified 500×400×400 mm
   box. Burner internals, detailed burner-to-firetube interfaces, and burner mounting are outside the
   current scope.

3. **Expansion tank interfaces not established.** Expansion tank nozzles, vents, drains, supports, and
   connecting pipes are not established by the available drawing evidence. The tank is modeled as a
   standalone hollow cylinder without vessel connections.

4. **Simplified flange geometry.** The ProcessInletFlange_A and ProcessOutletFlange_B are provisional
   simplified annular rings (Ø190 × 30 mm, flat face, no bolt pattern). They are not a complete
   dimensional representation of a 3"-600# RF flange. Raised face, bolt holes, neck, weld details, and
   material are not modeled and are not drawing-confirmed.

5. **No performance validation implied.** No thermal, hydraulic, pressure-vessel code, structural, or
   fabrication suitability is implied by geometric validity or by confirmed flow-path continuity.

6. **Net fill capacity is not total capacity.** The 468 US gallon customer net fill capacity is the
   capacity up to the marked net fill line only. It is not the vessel's total internal capacity, and no
   fill elevation is derived from it.

7. **Missing drawing dimensions remain assumptions.** Any drawing dimension not explicitly confirmed is
   labeled as MODELING ASSUMPTION, NOT SPECIFIED, or NOT VERIFIED. No provisional dimension is treated
   as a fabrication specification.

---

### 8.6 Review and Consistency

The following consistency checks were applied to this register:

- **No contradictory dimensions:** All OD/ID/radius/wall-thickness values are consistent across sections
  (e.g., NPS 3 Sch 40 OD 88.9 mm / ID 77.92 mm / wall 5.49 mm appears identically in Sections 8.2 and 8.3).
- **No drawing/assumption confusion:** Drawing-confirmed facts (Section 8.1) are strictly separated from
  standard-derived facts (Section 8.2) and modeling assumptions (Section 8.4). No assumption has been
  reclassified as drawing-confirmed.
- **No obsolete OD 76.2 mm interpretation:** The earlier incorrect ProcessCoilTube OD 76.2 mm value is not
  repeated; the verified OD 88.9 mm is used throughout.
- **No flow-performance claim:** Section 8.3 confirms geometric flow-path continuity only; it does not
  claim FireTube operational flow performance has been validated.
- **Historical records preserved:** Milestone records in Sections 5–7 are unchanged; this register
  consolidates without rewriting history.

---
