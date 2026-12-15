# Current State

## Latest verified state

- 2026-12-15: MCP document tools queue by resolved workspace and normalized
  document ID before starting FreeCAD; FIFO is local to one MCP server, and the
  child file lock still arbitrates access across processes. `fem_inspect`
  bypasses the queue and does not provide a transactional snapshot.

- HEAD: `44f994e` — feat(sketch): add geometry deletion (branch `feat/freecad-mcp`).
- Working tree contains uncommitted sketch geometry tools, the verified
  `sketch_edit_line` fix, and the verified `sketch_edit_ellipse` orientation
  fix; do not stage or commit without explicit request.
- Phase 4 M1 (shared application backend layer) and M2 (document & model
  inspection) are committed.
- Full test suite verified locally (Python 3.11.18): `uv run pytest -q -rs` →
  **385 passed, 9 skipped** (~31 s). Skips are FreeCAD-console-missing and
  opt-in real-Taiga integration tests; no FreeCAD / Taiga runtime available in
  this Linux environment.
- Real Windows integration test (`tests/test_taiga_integration.py`): **2 passed**
  against FreeCAD 1.1.4 at `E:\Softwares\FreeCAD\bin\freecadcmd.exe` with Taiga
  source at `G:\Cources\py\Projects\taiga-upstream-copy`.
- CLI argument transport uses FreeCAD's `--pass` mechanism (positional args
  after `--pass`) because `freecadcmd.exe` strips custom env vars and
  intercepts `--response` as its internal `--response-file` option.

## Implemented

- Milestones 0–7 are code-complete:
  - MCP server skeleton + `server_info` / `freecad_status` diagnostics.
  - FreeCAD bridge via one-shot child process (`freecad_bridge/`).
  - Direct parametric modeling tools: create box/cylinder, set_parameter,
    recompute, list/inspect, validate, save, export STEP, `boolean_cut`, tank,
    tubular coil.
  - Optional Taiga-S1 integration: isolated one-shot subprocess runtime with
    `taiga_status` and `taiga_score_actions`.
  - **Taiga build execution (`taiga_build`):** real isolated FreeCAD child
    process runs feasibility + Expert-driven execution loop, atomic FCStd save,
    metadata side-car, and in-child post-save validation (PartDesign-aware
    `Body.Tip.Shape` inspection).

## Product roadmap baseline (verified 2026-11-11)

- Canonical forward plan: [`docs/ROADMAP.md`](../docs/ROADMAP.md). Historical
  M0–M11 labels are preserved; planned roadmap continues at M12.
- **M12 — Capability evidence and tool discoverability (in progress):**
  - `tests/test_capability_discovery.py` — operation/tool registration parity,
    unknown-operation rejection, tool description presence, schema validity.
  - `tests/test_modeling_tool_params.py` — schema coverage extended to all 41
    `*Params` models (was 22).
  - `PROJECT_MEMORY/EVIDENCE.md` — evidence format and tier definitions (T1–T6).
- **M13 — Document and model lifecycle (substantially complete):** Core lifecycle
  operations implemented and tested: document hierarchy inspection
  (`get_document_hierarchy`), object metadata/identity (workspace meta side-cars,
  snapshot meta), safe object deletion (`delete_object`), Body feature reordering
  (`reorder_body_features`), Body.Tip inspection/management (`get_body_tip`,
  `set_body_tip`), recompute reporting, revision snapshot creation/listing
  (`create_snapshot`, `list_snapshots`), snapshot recovery/rollback
  (`restore_snapshot`), persistence/reopen validation (`validate_reopen`), and
  bounded model-state summaries (`build_model_state_snapshot`). Workflow
  pre-step snapshot + failure recovery implemented (`workflows.py`). No new M13
  core implementation required.
  - Sources: `src/freecad_mcp/freecad_bridge/runner.py`,
    `src/freecad_mcp/freecad_bridge/workspace.py`,
    `src/freecad_mcp/app/workflows.py`,
    `src/freecad_mcp/app/workflow_contracts.py`
  - Tests: `tests/test_document_snapshots.py`, `tests/test_snapshot_recovery.py`,
    `tests/test_model_state_snapshot.py`, `tests/test_runner.py` (hierarchy +
    delete/reorder tests), `tests/test_workflow_execution.py`
  - Deferred item (NOT a core gap): M18 Phase 1 GUI manual smoke-test not yet
    executed in a real FreeCAD GUI session. GUI work remains paused; this does
    not affect M13 core completion.
- **M17 — Native Assembly foundation (research gate complete, headless only):**
  Core native Assembly operations implemented and tested against headless
  FreeCAD 1.1.4: `assembly_create`, `assembly_add_component`,
  `assembly_create_joint`, `assembly_ground_component`, `assembly_solve`,
  `assembly_inspect`. Only Fixed/Revolute joints (D25 scope); GroundedJoint kept
  distinct; original linked objects verified unmodified; save/reopen persistence
  verified. Invalid joint type (e.g. Cylindrical) rejected with structured error.
  All M17 runtime evidence obtained through headless FreeCAD 1.1.4 via MCP bridge;
  GUI behavior deferred, not tested, not claimed as verified. GUI validation is
  not an M17 blocker. Research gate complete for Fixed/Revolute scope only.
  - Sources: `src/freecad_mcp/freecad_bridge/runner.py`,
    `src/freecad_mcp/app/modeling.py`, `src/freecad_mcp/app/direct.py`
  - Tests: `tests/test_freecad_integration.py` (M17 block, headless),
    `tests/test_runner.py` (M17 mocked handlers)
  - Deferred item (NOT a core gap): GUI implementation and GUI runtime
    validation for Assembly. GUI work remains paused; this does not affect M17
    core completion.
- `src/freecad_mcp/freecad_bridge/runner.py` owns the explicit `OPERATIONS`
  allowlist. It includes document/primitive/parameter/placement/recompute/
  inspection/validation/save/export, tank/coil, Cut/Fuse/Common, Sketcher
  geometry creation/edit/inspection, and the implemented PartDesign feature
  families. Verify operation details in source and tests rather than relying on
  this summary.
- Native FreeCAD Workbench and dockable GUI panel exist in
  `Mod/freecad_mcp_gui/`; panel calls `runner.handle_request` and shares
  operation logic. It is not yet a mature tree/selection/assembly manager.
- Taiga status/scoring are isolated and optional; `taiga_build` executes a
  particular Expert-driven child build with atomic save and post-save validation.
  `taiga_episode`/`taiga_benchmark` execute the native `Worker`/`HeadlessSession`
  policy path and were benchmarked in M20 Phase 4B: **5/5 geometry successes**
  (B1–B5) after the `NativeWorkerEnv` stdout-framing/timeout fix and a corrected
  B3 Goal input. A fair Method A/B comparison is still missing because no Method A
  run exists on the same goals; see `docs/m20-phase4b-results.md`.
- Bounded disposable console probes on FreeCAD 1.1.4 Revision 20260928 verified
  imports for Part, PartDesign, Sketcher, Assembly, Import, TechDraw, Path, Fem,
  Mesh, Draft, Arch and Spreadsheet. A PartDesign Pad recomputed to a valid solid
  and survived FCStd reopen plus parametric Length edit. A basic Sketcher
  horizontal constraint probe remained under-constrained. ImportGui is not
  available in console mode.
- Assembly module and native workbench source are present, but headless creation
  of `Assembly::Joint` by `Document.addObject` fails (`not a document object
  type`). Native hierarchy/joint solving/persistence remain unverified; no MCP or
  GUI Assembly abstraction should be planned before the roadmap's real-runtime
  gate passes.
- No production code was changed for the roadmap milestone. The worktree already
  contained modified `CURRENT_STATE.md`, `DECISIONS.md`, `TESTING.md`, and
  `CHANGELOG.md` before this task; preserve that unrelated work.

## Exposed MCP tools

`server_info`, `freecad_status`, `create_document`, `create_box`,
`create_cylinder`, `set_parameter`, `recompute`, `list_objects`,
`inspect_object`, `validate_document`, `save_document`, `export_step`,
`boolean_cut`, `boolean_fuse`, `boolean_common`, `tank`, `tubular_coil`,
`sketch_groove`, `sketch_pad`, `sketch_pocket`, `sketch_revolution`,
`partdesign_fillet`, `partdesign_chamfer`,
`partdesign_linear_pattern`, `partdesign_polar_pattern`,
`partdesign_mirrored`, `partdesign_thickness`,
`taiga_status`, `taiga_score_actions`, `taiga_build`.

## New files (Phase 1–3)

- `src/freecad_mcp/pathing.py` — shared path translation (WSL2↔Windows via
  `wslpath`, no shell interpolation).
- `src/freecad_mcp/freecad_bridge/taiga_runner.py` — FreeCAD-side Taiga build
  runner (child process only; imports FreeCAD/freecad_s1 lazily).
- `src/freecad_mcp/integrations/taiga/child.py` — parent-side `TaigaChildRunner`
  (argv-based `--pass` transport, diagnostics, error classification).
- `src/freecad_mcp/tools/taiga.py` — `taiga_build` MCP tool registration plus
  `TaigaBuildParams`/`TaigaBuildResult` contracts.

## New config settings

- `FREECAD_MCP_TAIGA_SOURCE` — Taiga-S1 source repository root (child imports
  `freecad_s1` from here). `None` → Taiga build unavailable.
- `FREECAD_MCP_TAIGA_BUILD_TIMEOUT_SECONDS` — per-build timeout (default 120s).

## Outstanding / known limitations

- Milestone 8 (documentation/release preparation) not started.
- FreeCAD required from Milestone 2 on; developed against FreeCAD 1.1.x on a
  Windows host; system Python cannot import FreeCAD; bridge uses the FreeCAD
  console interpreter.
- `subprocess.run` timeout does not kill the child on expiry (Python stdlib
  limitation); orphaned lock files handled by workspace stale-lock detection.
- Real FreeCAD integration not runnable in this Linux environment; gated behind
  `FREECAD_MCP_FREECAD_EXECUTABLE` + `FREECAD_MCP_TAIGA_SOURCE`.

## Task-specific notes

- 2026-11-08: real FreeCAD 1.1.4 Pocket integration tests pass for normal and
  reversed cuts. Pad and Pocket must be added to their Body; adding a standalone
  sketch changes Body.Tip, so the Pocket operation restores the prior Tip first.
  Reopened documents verify feature links, solid validity, volume, and cut depth.
  Windows FreeCAD can run from WSL; test workspaces must use Windows-visible paths.
- 2026-11-09: M11-B `partdesign_chamfer` (native PartDesign::Chamfer) implemented
  across runner.py, modeling.py, direct.py, panel.py, tests/test_runner.py,
  tests/test_app_backends.py, tests/test_freecad_integration.py. Verified on real
  FreeCAD 1.1.4: `PartDesign::Chamfer.Base` is `App::PropertyLinkSub` accepting
  `(object, [subelement_names])` such as `(Pad, ["Edge7"])`. The Chamfer `Size`
  property is set, `UseAllEdges = False`, `ChamferType` defaults to 'Equal distance'.
  Selective edge chamfering produces a valid solid and advances Body.Tip to the
  Chamfer. A native console probe using `(Pad, ['Edge7'])`, size 3 mm produced a
  valid solid and made Chamfer the Body tip. The runner uses Base subelement names
  rather than assigning detached edges to AddSubShape. Real-FreeCAD selective valid
  chamfer tests pass for one edge (Edge7) and multiple edges ([7, 9]); invalid
  inputs, save/reopen persistence, and failed-recompute disk rollback verified.
- 2026-11-09: M11-C `partdesign_linear_pattern` (native PartDesign::LinearPattern)
  implemented across runner.py, modeling.py, direct.py, panel.py,
  tests/test_runner.py, tests/test_app_backends.py, tests/test_freecad_integration.py.
  Verified on real FreeCAD 1.1.4: `PartDesign::LinearPattern` requires `BaseFeature`
  (target feature), `Originals = [target]` (required — without it the shape is NULL),
  `Direction` as a LinkSub reference `(object, [edge_subname])` to an edge parallel
  to the requested principal axis, `Length` (positive float), and `Occurrences`
  (int >= 2). `FreeCAD.Vector` (not `Part.Vector`) is used for axis direction
  comparison. Edge direction is found by checking each edge's tangent against the
  requested axis vector. All three axes (X_Axis, Y_Axis, Z_Axis) produce valid
  solids; volume scales with occurrence count. Save/reopen persistence and
  parametric editability verified. Real-FreeCAD tests pass for all three axes;
  invalid inputs, save/reopen persistence, and failed-recompute disk rollback verified.
- 2026-11-09: M11-D `partdesign_polar_pattern` (native PartDesign::PolarPattern)
  implemented across runner.py, modeling.py, direct.py, panel.py,
  tests/test_runner.py, tests/test_app_backends.py, tests/test_freecad_integration.py.
  Verified on real FreeCAD 1.1.4: `PartDesign::PolarPattern` requires `BaseFeature`
  (target feature), `Originals = [target]` (required — without it the shape is NULL),
  `Axis` as `App::PropertyLinkSub` `(object, [edge_subname])` referencing an edge
  parallel to the requested principal axis, `Angle` (finite positive float up to 360
  degrees), and `Occurrences` (int >= 2). `FreeCAD.Vector` is used for axis direction
  comparison; edge direction is found via `tangentAt(0.5)`. All three axes produce a
  single valid solid; volume scales non-linearly with angle and occurrences
  (360°×4 occurrences = 32000 for an 8000-volume base). Save/reopen persistence and
  parametric editability verified. Real-FreeCAD tests pass for all three axes,
  360° full rotation, 45° partial angle, invalid inputs, save/reopen persistence,
  and failed-recompute disk rollback.
- 2026-11-09: M11-E `partdesign_mirrored` (native PartDesign::Mirrored)
  implemented across runner.py, modeling.py, direct.py, panel.py,
  tests/test_runner.py, tests/test_app_backends.py, tests/test_freecad_integration.py.
  Verified on real FreeCAD 1.1.4: `PartDesign::Mirrored` requires `BaseFeature`
  (target feature), `Originals = [target]` (required — without it the shape is NULL),
  `MirrorPlane` as `App::PropertyLinkSub` `(object, [face_subname])` referencing a
  face whose normal is parallel to the requested principal plane normal
  (XY_Plane → Z normal, XZ_Plane → Y normal, YZ_Plane → X normal). Face normal is
  found via `normalAt(0.5, 0.5)`. All three planes produce a single valid solid
  (volume = 2 × base volume). Save/reopen persistence and parametric editability
  verified. Real-FreeCAD tests pass for all three planes, invalid inputs,
  save/reopen persistence, and failed-recompute disk rollback.
- 2026-11-09: M11-F `partdesign_thickness` (native PartDesign::Thickness)
  implemented across runner.py, modeling.py, direct.py, panel.py,
  tests/test_runner.py, tests/test_app_backends.py, tests/test_freecad_integration.py.
  Verified on real FreeCAD 1.1.4: `PartDesign::Thickness.BaseFeature` links the
  target feature, `Value` (Quantity, settable as float in mm) is the wall
  thickness, `Reversed` (bool) controls the offset direction. FreeCAD 1.1.4
  exposes only Mode='Skin' (no Inward/Outward enumeration). Faces to remove are
  set via `Base` as a LinkSub `(object, [face_subname1, ...])` (e.g. `(Pad,
  ['Face6'])`); 1-based face indices are converted to `FaceN` subnames. Without
  removed faces the solid matches base volume (ineffective); with removed faces
  volume reduces for inward direction and increases for outward direction (e.g.
  24000 -> 10128 for one face inward). Volume validation is direction-aware:
  inward requires result volume < base volume; outward only requires result
  volume != base volume. `body.addObject()` must be called explicitly to advance
  Body.Tip. Save/reopen persistence and parametric editability verified.
  Real-FreeCAD tests pass for outward (volume increases) and inward (volume
  decreases) directions, single and multiple removed faces, invalid face indices,
  save/reopen persistence, and failed-recompute disk rollback.
- 2026-11-09: M11-G `sketch_revolution` (native PartDesign::Revolution)
  **VERIFIED FIX on real FreeCAD 1.1.4:**
  `ReferenceAxis` now uses sketch edge subnames (`(sketch, ["EdgeN"])`) instead of
  `(body.Origin, [axis])` or origin axis object references.

  VERIFIED FreeCAD 1.1.4 behavior:
  - Body.Origin.Group is EMPTY; axes are in Origin.OriginFeatures but referencing
    them gives "out of allowed scope" or "Unsupported geometry type".
  - OriginFeature X_Axis/Y_Axis: "Revolve axis intersects the sketch" → NULL.
  - OriginFeature Z_Axis: "Axis must not be perpendicular to the sketch plane" → NULL.
  - **Sketch edge subnames WORK:** (sketch, ["Edge1"]) → Axis=Vector(1,0,0), valid
    solid, Volume=113097. (sketch, ["Edge2"]) → Axis=Vector(0,1,0), valid solid,
    Volume=150796.

  Added `_find_revolution_axis_edge()` (runner.py:5467) that finds sketch edges
  parallel to the requested global axis, accounting for sketch Placement rotation.
  X_Axis and Y_Axis are supported via sketch edges. Z_Axis cannot be supported on
  XY-plane sketches (FreeCAD rejects perpendicular axis) → clear validation error.

  All 14 mock tests (test_runner.py) and 9 backend tests (test_app_backends.py)
  pass; full suites 479 passed. Real-FreeCAD integration tests updated:
  X/Y axis tests expect success with tree assertion; Z_Axis test expects rejection;
  invalid axis/angle/missing-sketch tests unchanged; parametric editability and
  save/reopen tests use X_Axis.
- Shared agent skills and persistent project memory were added under
  `.agents/skills/` and `PROJECT_MEMORY/`; root `AGENTS.md` routes agents to them.
- `gen_traceback.py` is an unrelated untracked file; do not modify or stage it.
- 2026-11-12: added native `PartDesign::Body` creation via MCP (`create_body`
  operation + `create_body` tool) to close the Body -> Sketch -> Pad workflow gap.
  `runner.py`: new `OP_CREATE_BODY` + `_op_create_body` handler (creates
  `PartDesign::Body`, atomic save, revision bump, name-clash rejection); `_op_sketch_pad`
  now also reuses an explicitly named existing Body even when the sketch is not yet
  a member. `modeling.py`: `CreateBodyParams`/`CreateBodyResult` schemas and the
  `create_body` MCP tool. Verified: mock tests (test_runner.py) + schema tests
  (test_modeling_schemas.py) pass; real FreeCAD 1.1.4 via MCP stdio confirms
  `create_body` returns `PartDesign::Body` with `features: 0` and rejects name
  clashes, and `sketch_pad(body_name="Body")` reuses the explicitly created Body
  (fails only on empty profile, not on lock/body-missing). Native probe confirms a
  Body->Sketch->Pad Pad recomputes to a valid solid (Tip=Pad, volume=1000).
- 2026-11-12: Fixed sequential MCP stdio lock leak in `_op_sketch_add_rectangle`
  (runner.py). The success-path `release_lock` and success return were unreachable
  code sitting inside the `except` block after `return _fail(...)`, so every
  successful `sketch_add_rectangle` left a stale lock file with the child's PID,
  causing the next bridge call to fail with "document locked by alive process".
  Dedented `release_lock` and the success return to sit after the `try/except`
  block (matching all other sketch handlers). Added regression test
  `test_sequential_operations_after_sketch_add_rectangle` (test_runner.py) that
  calls `sketch_add_rectangle` then `create_box` and verifies no stale lock.
  Real FreeCAD 1.1.4 via MCP stdio: complete Body→Sketch→Pad workflow
  (create_document→create_body→create_sketch→sketch_add_rectangle→sketch_pad→
  get_body_tip→inspect_object) passes with no leftover lock files.
- 2026-11-12: Implemented M14.2 — `sketch_add_constraint` operation + MCP tool for adding
  native Sketcher constraints to existing sketches. Supported types: Horizontal, Vertical,
  Distance, Radius, Diameter, Angle (Coincident excluded — crashes FreeCAD 1.1.4 headless).
  Changes: runner.py (new OP_SKETCH_ADD_CONSTRAINT + `_op_sketch_add_constraint` handler,
  registered in OPERATIONS), modeling.py (`SketchAddConstraintParams`/`SketchAddConstraintResult`
  schemas + `sketch_add_constraint` tool), direct.py (input validation). Constructor
  signatures verified against FreeCAD 1.1.4: `Constraint(type, idx)`, `Constraint(type, idx, value)`,
  `Constraint(type, idx1, idx2, value)`. CRITICAL BUG FOUND: `Sketcher.Constraint(type)` without
  a geometry index crashes FreeCAD 1.1.4 headless — removed that call. Validation rejects
  unsupported types, bad indices, missing/non-finite values, and geometry-type mismatches.
  Tests: 15 mock tests + 3 schema tests + 4 real FreeCAD integration tests all pass.
- 2026-11-12: Implemented M14.3 — `sketch_delete_constraint` operation + MCP tool for deleting
  native Sketcher constraints from existing sketches. Changes: runner.py (new OP_SKETCH_DELETE_CONSTRAINT
  + `_op_sketch_delete_constraint` handler, registered in OPERATIONS), modeling.py
  (`SketchDeleteConstraintParams`/`SketchDeleteConstraintResult` schemas + `sketch_delete_constraint`
  tool), direct.py (input validation for constraint_index). Captures deleted constraint details before
  removal, reports constraint_count_before/after and solver state (fully_constrained, degrees_of_freedom).
  Validation rejects non-integer/boolean indices, out-of-range indices, and missing sketches. Invalid
  requests leave the document unchanged. Tests: 6 mock tests + 3 schema tests + 3 real FreeCAD integration
  tests all pass.
- 2026-11-12: Implemented M14.4 — `sketch_edit_constraint` operation + MCP tool for editing
  native Sketcher constraints in existing sketches. Changes: runner.py (new OP_SKETCH_EDIT_CONSTRAINT
  + `_op_sketch_edit_constraint` handler, registered in OPERATIONS), modeling.py
  (`SketchEditConstraintParams`/`SketchEditConstraintResult` schemas + `sketch_edit_constraint`
  tool), direct.py (input validation). Uses delete + recreate with atomic rollback: captures
  original constraint details before deletion, validates replacement before mutation, restores
  original on replacement failure, reports both failures if rollback fails. Supported types:
  Horizontal, Vertical, Distance, Radius, Diameter, Angle. Returns constraint_before,
  constraint_after, constraint_count_before/after, fully_constrained, degrees_of_freedom,
  meta_before. Tests: 12 mock tests + 3 schema tests + 5 real FreeCAD integration tests all pass
  (including a close/reopen persistence test verifying edited constraint type, geometry
  references, and value survive document save/close/reopen).
- 2026-11-12: Added M14 E2E test `test_real_freecad_sketch_constraints_end_to_end`
  covering the complete constraint lifecycle through MCP stdio: create_document/save,
  create_sketch, sketch_add_rectangle, inspect_sketch, sketch_add_constraint (Horizontal +
  Distance), sketch_edit_constraint (value change), sketch_delete_constraint, and
  save/close/reopen persistence. Verifies solver fields (fully_constrained bool,
  degrees_of_freedom int) at every checkpoint and uses actual returned constraint indices.
  Passes against real FreeCAD 1.1.4 via MCP stdio.
- 2026-11-16: **M18 Phase 1 — Model Tree & Lifecycle GUI implemented and hardened**:
  - **Backend (`get_document_hierarchy`)**: New bridge operation in `runner.py` and MCP tool in `modeling.py` exposing ownership hierarchy (Body.Group, Assembly.Group, JointGroup.Group) separately from InList/OutList dependencies. Includes `HierarchyNode`, `DocumentHierarchy`, `GetDocumentHierarchyParams` Pydantic models.
  - **GUI Panel (`Mod/freecad_mcp_gui/panel.py`)**: Hierarchical model tree with ownership columns; dependency inspector (InList/OutList) as separate panel; bidirectional 3D view ↔ tree selection sync via `FreeCADGui.Selection.addObserver`/`removeObserver` with proper lifecycle; context menu with Delete, Reorder (Body features only), Set Tip actions; tree-state preservation (expanded/selected) across refreshes; all 35 `_objects_list.clear()` calls replaced with `_on_refresh_tree()`.
  - **Hardening 1 — SelectionObserver lifecycle**: Added `self._dock.destroyed.connect(self._unregister_selection_observer)` for reliable cleanup on dock destruction (workbench switch, FreeCAD close, panel destruction without explicit `hide()`).
  - **Hardening 2 — Reorder action eligibility**: "Reorder in Body…" only enabled for objects whose parent in tree is a Body (PartDesign::Body feature children); not shown for Body containers, Assemblies, Links, Joints, or root objects.
  - **Hardening 3 — Backend tests**: Added 6 focused tests for `get_document_hierarchy` covering Body.Group ordering + Tip, root objects, Assembly components vs JointGroup, dependency separation from ownership, multiple bodies + root objects, Joint/GroundedJoint representation.
  - **Test results**: 6 new hierarchy tests + 534 test_runner + 33 body/tip/dependency tests + 13 M16 E2E + 14 sketch_hole = **594 focused tests passed**; pyright clean (expected PySide6/FreeCAD missing-import errors outside FreeCAD env).
  - **Unexecuted**: Real FreeCAD GUI manual smoke-test (panel open/close/destroy, tree refresh/state, selection sync both directions, context menu actions, assembly hierarchy, dependency inspector separation) remains to be executed in a real FreeCAD GUI session.
  - **GUI development paused**: After M18 Phase 1, GUI work is intentionally paused. Future GUI development will resume after core MCP roadmap milestones (M19-M20) with an Agent Collaboration Environment direction.

## Taiga-S1 integration (verified 2026-11-03)

### Runtime compatibility (VERIFIED)
- **Upstream:** `/mnt/g/tmp_kilo_exp/taiga_src`, pinned commit
  `84fdd19c487658a59805531fa306fa40e8f72555`
- **FreeCAD:** 1.1.4 on Windows at `E:\Softwares\FreeCAD`, embedded Python 3.11.14
- **Launch from WSL2:** Possible when `FREECAD_PYTHON` and `FREECAD_LIB` set to
  Windows paths; `freecad_s1` must be on PYTHONPATH for FreeCAD Python

### Expert-driven execution (VERIFIED)
- Goal parsing works without external deps (`freecad_s1.schema.Goal.from_json`)
- Expert-driven Worker execution works without PyTorch, safetensors, or trained
  model weights
- Worker executes Goals via Expert actions; learned Policy is optional

### Build lifecycle (VERIFIED on Windows)
- Feasibility session + separate execution session; `build_target` returns
  detached target shape valid after feasibility session closes
- `Std_Undo` = failure in feasibility, recovery in execution
- Empty Expert result (`[]`) = unrecoverable failure; `Done` = completion
- Step budget: `2 * expert_plan_length + 6`
- IoU threshold: `>= 0.99` for success
- Detached target does not leak into execution session
- Atomic FCStd save (temp `.fcstd` + `os.replace`) while document open
- Metadata side-car separate from FCStd; `artifact_written=true,
  metadata_written=false` when metadata fails
- Lock held through feasibility, execution, save, metadata, post-save validation;
  released in `finally` on every path
- In-child post-save validation reopens saved artifact via `FreeCAD.openDocument`
- PartDesign-aware validation inspects `Body.Tip.Shape` only (not sketches,
  origin objects, wires)

### Architecture (VERIFIED decisions)
- **Method A:** OpenCode/LLM → FreeCAD MCP → direct FreeCAD modeling tools
- **Method B:** OpenCode/LLM + Taiga Task Planner Skill → Goal JSON → FreeCAD
  MCP → Taiga Worker + Expert → FreeCAD
- `freecad_bridge/runner.py` remains Method A only; no Taiga execution logic
- Parent process never imports `FreeCAD` or `freecad_s1`; child imports them
  lazily
- Request/response via argv (`--pass` positional args), not env vars
- FreeCAD child alone owns the document lock

### Current status (VERIFIED)
- `taiga_build` **implemented and committed** (`1949a5b`).
- Next: Milestone 8 (documentation/release preparation).

### Sketch line editing API (VERIFIED 2026-11-07, FreeCAD 1.1.4)

- FreeCAD 1.1.4 `Sketcher.SketchObject` has **no** `setGeometry`, `setLine`, or
  `replaceGeometry` method. The earlier `setGeometry` implementation was invalid.
- `Geometry` is an assignable property (list). Installed FreeCAD examples use the
  supported pattern: mutate the geometry copy's `StartPoint`/`EndPoint`, then
  assign the full list back (`sketch.Geometry = geometry_list`), followed by
  `doc.recompute()`.
  - `Mod/Sketcher/SketcherExample.py` assigns `f.Geometry = [...]`.
  - `Mod/Draft/draftguitools/gui_edit_sketcher_objects.py` mutates a line and
    assigns `obj.Geometry = [line]`.
- Verified on real FreeCAD 1.1.4: whole-list assignment keeps the same index,
  unrelated geometry, constraints, construction state, and geometry ID when the
  existing geometry object is mutated and reassigned. Constructing a *new*
  `Part.LineSegment` changes the geometry ID (construction defaults can also
  change), so prefer mutate-and-reassign.
- `sketch_edit_line` now uses this pattern; it still rejects geometry referenced
  by constraints.
- Tests: full suite 521 passed, 40 skipped (Linux); real FreeCAD integration
  `tests/test_freecad_integration.py -k "sketch_edit_line"` 2 passed against
  FreeCAD 1.1.4.

### Sketch ellipse rotation API (VERIFIED 2026-11-07, FreeCAD 1.1.4)

- `Part.Ellipse` has **no** `MajorDirection` or `MinorDirection` attributes.
  The real orientation API is `AngleXU` (radians, read-only in practice),
  `XAxis`/`YAxis` (read-only in practice), `Axis`, `Location`/`Center`.
  Setting `AngleXU`, `XAxis`, or `YAxis` silently has no effect.
- `Part.Ellipse.rotate(placement)` mutates the conic in place. It accepts exactly
  one `Base.Placement` argument (not axis+angle, not Rotation). The placement's
  rotation angle is interpreted in **degrees** in FreeCAD 1.1.4 (e.g.
  `Rotation(Vector(0,0,1), 30)` → `AngleXU = pi/6`).
- Absolute orientation: read current `AngleXU` (degrees), then rotate by
  `rotation_deg - current_angle_deg` about the ellipse centre. Rotating by the
  raw requested angle is relative and fails to reset/rotate predictably on
  repeated edits.
- Verified on real FreeCAD 1.1.4: repeated edits (30° → 0° → 45° → 360° →
  -30°) set the requested absolute angle; centre/radii correct; geometry index,
  geometry ID, construction state, unrelated geometry, and constraints
  unchanged; orientation and construction state preserved after save/reopen.
- `sketch_edit_ellipse` now uses mutate-and-reassign of `sketch.Geometry` plus
  `Part.Ellipse.rotate(Placement(center, Rotation(+Z, delta_deg)))`; constraint
  rejection behavior unchanged.
- Tests: focused `tests/test_runner.py -k "sketch_edit_ellipse or inspect_sketch"`
  26 passed; real FreeCAD integration
  `tests/test_freecad_integration.py -k "sketch_edit_ellipse"` 2 passed
  (Windows `freecadcmd.exe` launched from WSL).

### M20 Phase 4B native Taiga benchmarks (VERIFIED 2026-11-18)

Full record: `docs/m20-phase4b-results.md`. Harness: `taiga_benchmark` →
`integrations/taiga/benchmark.py` (native policy, no custom loop/executor).

- Results: **5/5 `geometry_success`** — B1 `base_box` 40×30×8; B2 `base_cyl`
  r20/h15; B3 box 50×40×10 + hole r5 (17/40 steps, expert 17); B4 cyl + hole +
  polar pattern (18/42 steps, expert 18); B5 box 40×30×10 + `fillet_vertical` r2.
- **B3 `model_failure` retracted.** The old diagnostic harness omitted the
  worker-provided `target` from the Goal. With the real Goal the policy selects
  `Select:Face+Z` at 0.999998 instead of `Std_Undo` (0.000002) on the identical
  post-`Pad` state; without `target` the same state scores `Std_Undo` 0.573618.
- **B4 `runtime_failure` superseded.** Both failures traced to `NativeWorkerEnv`
  stdout framing: FreeCAD progress fragments left an unterminated line before the
  `@@S1` response, which the strict line-prefix check dropped, blocking
  `recv()` forever (timeout stored but unused). Fixed with a buffered
  framing-tolerant reader plus enforced timeout and deterministic cleanup in
  `src/freecad_mcp/integrations/taiga/native_worker_env.py`; no Taiga source,
  policy, model, goals, executors or classification logic changed.
- Fix verification: `tests/test_taiga_native_worker_env.py` 17 passed; combined
  focused Taiga runs 47 passed and 57 passed; pyright 0 errors; `git diff --check`
  clean; real MCP B3 and B4 reruns succeeded.
- Independent validation: volume/bbox match analytic expectations (B3
  `19214.6018 mm³`; B4 `31893.44861924358 mm³`, 0.000 % error, bbox
  `[60, 60, 12]`), and save/reopen passed in a fresh process. B4 validator raw
  output preserved as `reopen_solid_count=14`, `reopen_volume_mm3=null` (in-memory
  solid count is 1). Native IoU is against the expert's own target and is not
  independent proof of correctness.
- B5 was initially misclassified: the expected volume used height 8
  (`9565.66 mm³`) instead of 10. Correct value is
  `12000 − 4·(4−π)·10 = 11965.663706 mm³`; the fresh-process reopen of
  `freecad-mcp-workspace/benchmarks/ebad54364eae/b5_box_fillet_vertical.fcstd`
  gave volume `11965.663706`, bbox `(40, 30, 10)`, 1 valid solid,
  `Fillet.Base = (Pad, ['Edge1','Edge2','Edge5','Edge8'])`, radius `2.0`.
- Method A/B comparison: not supported by existing data. Method A fixtures are
  primitives (box 10×5×3, cylinder r2/h4) and no Method A run exists on the
  B1–B5 goals, so completion/operation-count/elapsed-time comparison is
  unmeasured.
- Artifacts remain untracked under `freecad-mcp-workspace/benchmarks/`: B1 (×3),
  B2, B4 (`c7685e00c4ee/b4_cyl_hole_pattern.fcstd`) and B5; no B3 artifact
  directory is present.

### Phase 0 verification (2026-11-03) — read-only experiments
All run against real FreeCAD 1.1.4 embedded Python and Taiga upstream at
`/mnt/g/tmp_kilo_exp/taiga_src`. No repo source modified during experiments.

- **E1 path/envelope I/O — PASS:** Windows `G:\`, WSL `/tmp`, and UNC
  `\\wsl.localhost\Debian\tmp\` all readable/writable. Paths with spaces +
  non-ASCII OK. `freecadcmd.exe` strips custom env vars. Workaround: argv
  transport via `--pass`.
- **E2 build_target detached lifecycle + IoU — PASS:** detached Compound
  (1 solid, vol 9147.61) valid after session close; Expert reaches `Done`;
  IoU = 1.0 >= 0.99.
- **E3 atomic save/metadata/locking — PASS:** atomic_save OK; meta read/write
  OK; locking acquire/reacquire/reclaim-stale OK.
- **E4 post-save validation + Method A/B isolation — PASS:** inspect
  `Body.Tip.Shape` instead of every object; Method A runner independent of
  Taiga.

---
