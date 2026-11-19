# Changelog

## Current task

- **M17 — Native Assembly research gate complete (headless only)**
  (2026-11-19; documentation clarification): All M17 runtime evidence obtained
  through headless FreeCAD 1.1.4 via MCP bridge. Core operations verified:
  `assembly_create`, `assembly_add_component`, `assembly_create_joint`,
  `assembly_ground_component`, `assembly_solve`, `assembly_inspect`. Only
  Fixed/Revolute joints (D25 scope); GroundedJoint kept distinct; original linked
  objects verified unmodified; save/reopen persistence verified. Invalid joint
  type (e.g. Cylindrical) rejected with structured error. GUI implementation
  and GUI runtime validation deferred — GUI behavior not tested, not claimed as
  verified, and not an M17 blocker. Research gate complete for Fixed/Revolute
  scope only.
- **M13 — Document and model lifecycle marked substantially complete**
  (2026-11-19; documentation correction only): Core lifecycle operations verified
  implemented and tested: document hierarchy inspection (`get_document_hierarchy`),
  object metadata/identity (workspace meta side-cars, snapshot meta), safe object
  deletion (`delete_object`), Body feature reordering (`reorder_body_features`),
  Body.Tip inspection/management (`get_body_tip`, `set_body_tip`), recompute
  reporting, revision snapshot creation/listing (`create_snapshot`, `list_snapshots`),
  snapshot recovery/rollback (`restore_snapshot`), persistence/reopen validation
  (`validate_reopen`), and bounded model-state summaries (`build_model_state_snapshot`).
  No new M13 core implementation required. Deferred item (not a core gap): M18
  Phase 1 GUI manual smoke-test not yet executed in a real FreeCAD GUI session;
  GUI work remains paused.
  - Sources: `src/freecad_mcp/freecad_bridge/runner.py`,
    `src/freecad_mcp/freecad_bridge/workspace.py`,
    `src/freecad_mcp/app/workflows.py`,
    `src/freecad_mcp/app/workflow_contracts.py`
  - Tests: `tests/test_document_snapshots.py`, `tests/test_snapshot_recovery.py`,
    `tests/test_model_state_snapshot.py`, `tests/test_runner.py`,
    `tests/test_workflow_execution.py`
  - Documentation updated: `PROJECT_MEMORY/CURRENT_STATE.md`, `docs/ROADMAP.md`.

- **M20 Phase 4B — native Taiga benchmarks finalized, all five scenarios
  `geometry_success`** (2026-11-18; documentation plus the previously recorded
  `NativeWorkerEnv` runtime fix):
  - **B3 `model_failure` retracted.** The old diagnostic harness built the Goal
    without the worker-provided `target`. On the identical post-`Pad` state the
    real Goal scores `Select:Face+Z` 0.999998 vs `Std_Undo` 0.000002; without
    `target` the same state scores `Std_Undo` 0.573618. The in-pipeline blocker
    was stdout framing, not policy. MCP rerun: `geometry_success`, 17/40 steps
    (expert 17), IoU 1.0, agreement 1.0, deviations 0, analytic volume
    `19214.6018 mm³`.
  - **B4 `runtime_failure` superseded.** The 300 s timeout had the same framing
    cause. MCP rerun: `geometry_success`, 18/42 steps (expert 18), IoU 1.0,
    agreement 1.0, deviations 0, volume `31893.44861924358 mm³` (0.000 % error),
    bbox `[60, 60, 12]`, save/reopen in a fresh process. Validator raw output
    `reopen_solid_count=14`, `reopen_volume_mm3=null` preserved; in-memory solid
    count is 1.
  - **`NativeWorkerEnv` fix recorded**: buffered framing-tolerant stdout reader
    (prefix located anywhere, trailing bytes preserved), enforced receive timeout
    with structured `WorkerTimeoutError`/`WorkerProtocolError`, deterministic
    worker/reader cleanup. Focused tests: 17 passed (`test_taiga_native_worker_env.py`),
    combined runs 47 and 57 passed, pyright 0 errors, `git diff --check` clean.
  - B5 initial misclassification (expected-volume constant using h=8,
    `9565.66` instead of `12000 − 4·(4−π)·10 = 11965.663706`) remains recorded;
    fresh-process inspection confirmed correct geometry.
  - Totals: **5/5 geometry successes**. Method A/B comparison remains
    **unmeasured**: no Method A run exists on the B1–B5 goals and no
    completion-time or operation-count data is available.
  - Record: `docs/m20-phase4b-results.md`; roadmap M20 status and project state
    updated.
- **M18 Phase 1 — Model Tree & Lifecycle GUI implemented and hardened** (working tree, not committed):
  - Backend: `get_document_hierarchy` operation in `runner.py` + MCP tool in `modeling.py` with `HierarchyNode`/`DocumentHierarchy`/`GetDocumentHierarchyParams` schemas exposing ownership hierarchy (Body.Group, Assembly.Group, JointGroup.Group) separately from InList/OutList dependencies.
  - GUI: Hierarchical model tree in `Mod/freecad_mcp_gui/panel.py` with dependency inspector, bidirectional 3D view ↔ tree selection sync via `FreeCADGui.Selection.addObserver`/`removeObserver`, context menu (Delete, Reorder Body features, Set Tip), tree-state preservation across refreshes; 35 `_objects_list.clear()` calls replaced with `_on_refresh_tree()`.
  - Hardening 1: SelectionObserver cleanup on dock destruction (`self._dock.destroyed.connect`).
  - Hardening 2: Reorder action eligibility limited to Body features only.
  - Hardening 3: 6 focused backend tests for `get_document_hierarchy` added to `test_runner.py`.
  - Automated tests: 6 new hierarchy tests + 534 test_runner + 33 body/tip/dependency + 13 M16 E2E + 14 sketch_hole = 594 focused tests passed; pyright clean (expected PySide6/FreeCAD missing-import errors).
  - **Not yet executed**: Real FreeCAD GUI manual smoke-test (panel open/close/destroy, tree refresh/state, selection sync both directions, context menu actions, assembly hierarchy, dependency inspector separation).
  - **GUI development paused**: After M18 Phase 1, GUI work is intentionally paused. Future GUI development will resume after core MCP roadmap milestones (M19-M20) with an Agent Collaboration Environment direction.
- M17 Native Assembly foundation implemented (research gate had PASSED on
  FreeCAD 1.1.4): six allowlisted bridge operations (`assembly_create`,
  `assembly_add_component`, `assembly_create_joint`, `assembly_ground_component`,
  `assembly_solve`, `assembly_inspect`) with MCP tools, Pydantic schemas, and
  shared-layer validation. Only Fixed/Revolute joints; GroundedJoint kept
  distinct; original linked objects verified unmodified; save/reopen
  persistence verified. 8 mock tests + 6 native 1.1.4 integration tests pass.
  Working tree only; not committed.
- Product architecture research and canonical forward roadmap documented in
  `docs/ROADMAP.md`, including FreeCAD 1.1.4 capability evidence, explicit
  Assembly research gate, shared GUI/MCP boundary, solver isolation, and M12+
  acceptance-driven milestones. Documentation only; no CAD operation code added.
- Sketch ellipse editing (`sketch_edit_ellipse`) orientation fixed against the
  verified FreeCAD 1.1.4 API: no `MajorDirection`/`MinorDirection`; use in-place
  `Part.Ellipse.rotate(Placement(...))` with an absolute angle delta. Focused
  unit and real FreeCAD integration tests pass. Changes are in the working
  tree, not committed.
- Sketch line editing (`sketch_edit_line`) fixed against the verified FreeCAD
  1.1.4 API: no `setGeometry`/`setLine`; use mutate-and-reassign of the
  `Geometry` property. Real FreeCAD integration tests pass. Changes are in the
  working tree, not committed.
- Added shared agent skills (`.agents/skills/token-saver`,
  `.agents/skills/project-memory`) and persistent project memory
  (`PROJECT_MEMORY/`), plus root `AGENTS.md` routing agents to them.
- Added native `PartDesign::Body` creation via MCP (`create_body` operation +
  `create_body` tool) to close the Body -> Sketch -> Pad workflow gap; `_op_sketch_pad`
  now also reuses an explicitly named existing Body. Focused unit and real FreeCAD
  1.1.4 integration tests pass. Changes are in the working tree, not committed.

## Milestones

- M0–M1: project init, MCP server skeleton, diagnostics — done.
- M2: FreeCAD bridge (connection/version diagnostics) — done.
- M3: direct modeling tools (incl. `boolean_cut`) — done.
- M4: tank and tubular coil geometry — done.
- M5: Taiga-S1 investigation and adapter contract — done.
- M6: isolated Taiga-S1 runtime (`taiga_status`, `taiga_score_actions`) — done
  (`396c45a`).
- M7: Taiga build execution (`taiga_build`) — done
  (`1949a5b` feat: add real Taiga FreeCAD build execution).
- M8: documentation and release preparation — planned.

## Recent commits

- `1949a5b` feat: add real Taiga FreeCAD build execution (HEAD).
- `df225fd` feat: add Taiga goal validation and build runtime.
- `b2b090a` feat: add cross-platform pathing and bridge transport.
- `a078b6e` chore: ignore local Kilo configuration.
- `54461ac` docs: add Taiga planning skill and update project memory.
- `396c45a` feat: add Taiga-S1 integration foundation.
- `ae62d24` Merge branch `feat/freecad-mcp`.
- `3f98a94` feat: add boolean cut modeling tool.

Record meaningful milestones here, not every minor edit.

---
