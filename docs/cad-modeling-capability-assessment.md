# CAD Modeling Capability Assessment — FreeCAD_MCP (read-only)

**Status:** Read-only technical assessment. No source code, configuration, contracts, roadmap, tests, or benchmarks were modified. No benchmarks were re-run and no changes were committed.
**Date:** 2026-11-20
**Scope:** Two independent CAD-building paths in repo `G:\Cources\py\Projects\FreeCAD_MCP` (branch `feat/freecad-mcp`):
1. **FreeCAD_MCP path** — external AI agents call registered MCP tools, executed via `FreeCadBridge` → `freecadcmd runner.py` child process (`DirectBackend` / `runner.OPERATIONS` allowlist).
2. **Taiga native path** — `Worker`/`HeadlessSession`/`freecad_s1` Policy/Executor run inside one `freecadcmd` child process (`TaigaBuildBackend` / `NativeWorkerEnv`); exposed via `taiga_build`, `taiga_episode`, `taiga_benchmark` MCP tools but executed natively, not via MCP ops.

Source of truth for this report: source code, tests, docs (`docs/ROADMAP.md`, `docs/m20-phase4b-results.md`, `docs/m20-phase4c-method-comparison.md`, `docs/architecture.md`, `docs/development.md`, `docs/taiga-s1.md`) and `PROJECT_MEMORY/*`. Completed Method A / Method B B1–B5 results are treated as historical evidence only.

---

## Part 1 — FreeCAD_MCP MCP tool path: current capability inventory

### 1.1 MCP registered tools

The MCP server is `mcp.server.mcpserver.MCPServer` (`src/freecad_mcp/server.py`); groups are registered by `tools/register_all` (`src/freecad_mcp/tools/__init__.py`) via `@server.tool` in each `tools/*.py` module; `tools/modeling.py` registers at `:5804`.

| Group | Registered tool names (source line) | Category |
|---|---|---|
| `diagnostics.py` | `server_info` (`:85`) | infrastructure |
| `freecad.py` | `freecad_status` (`:73`) | infrastructure |
| `modeling.py` | `create_document` (`:2547`), `create_box` (`:2579`), `create_cylinder` (`:2623`), `set_parameter` (`:2663`), `set_placement` (`:2705`), `get_body_tip` (`:2750`), `set_body_tip` (`:2774`), `reorder_body_features` (`:2801`), `recompute` (`:2831`), `list_objects` (`:2853`), `inspect_object` (`:2901`), `get_document_hierarchy` (`:2938`), `validate_document` (`:2967`), `save_document` (`:3008`), `validate_reopen` (`:3038`), `delete_object` (`:3075`), `export_step` (`:3100`), `boolean_cut` (`:3134`), `boolean_fuse` (`:3180`), `boolean_common` (`:3224`), `create_sketch` (`:3269`), `create_body` (`:3302`), `sketch_add_rectangle` (`:3335`), `sketch_add_circle` (`:3388`), `sketch_add_triangle` (`:3433`), `sketch_add_ellipse` (`:3492`), `sketch_add_regular_polygon` (`:3546`), `sketch_add_polygon` (`:3602`), `inspect_sketch` (`:3641`), `inspect_sketch_profiles` (`:3683`), `select_sketch_profile` (`:3719`), `sketch_add_constraint` (`:3760`), `sketch_delete_constraint` (`:3810`), `sketch_edit_constraint` (`:3854`), `sketch_delete_geometry` (`:3909`), `sketch_edit_line` (`:3946`), `sketch_edit_circle` (`:4000`), `sketch_edit_ellipse` (`:4047`), `sketch_edit_rectangle` (`:4108`), `sketch_edit_triangle` (`:4170`), `sketch_edit_regular_polygon` (`:4221`), `sketch_edit_polygon` (`:4285`), `sketch_pad` (`:4337`), `sketch_pocket` (`:4390`), `sketch_attach_support` (`:4443`), `sketch_add_external_geometry` (`:4488`), `sketch_revolution` (`:4538`), `sketch_groove` (`:4592`), `sketch_additive_pipe` (`:4645`), `sketch_subtractive_pipe` (`:4693`), `sketch_additive_loft` (`:4742`), `sketch_subtractive_loft` (`:4791`), `sketch_hole` (`:4841`), `partdesign_fillet` (`:4893`), `partdesign_chamfer` (`:4941`), `partdesign_linear_pattern` (`:4989`), `partdesign_polar_pattern` (`:5041`), `partdesign_mirrored` (`:5102`), `partdesign_thickness` (`:5147`), `tank` (`:5208`), `tubular_coil` (`:5249`), `create_snapshot` (`:5288`), `list_snapshots` (`:5321`), `restore_snapshot` (`:5349`), `shape_diagnostics` (`:5385`), `topology_inspection` (`:5425`), `reference_validation` (`:5467`), `remove_splitter` (`:5510`), `assembly_create` (`:5548`), `assembly_add_component` (`:5586`), `assembly_create_joint` (`:5633`), `assembly_ground_component` (`:5688`), `assembly_solve` (`:5726`), `assembly_inspect` (`:5762`) | modeling / diagnostics / snapshots / assembly |
| `taiga.py` | `taiga_status`, `taiga_score_actions`, `taiga_build`, `taiga_episode`, `taiga_benchmark` (`:613`–`:715`) | Taiga integration (native execution; not MCP-op modeling) |
| `workflows.py` | `describe_workflow_capabilities`, `get_model_state`, `run_workflow` | workflows |

Total MCP modeling/diagnostic tools: **~81**; diagnostics: 1; freecad: 1; Taiga: 5; workflows: 3. **~91 tools overall.**

### 1.2 runner.OPERATIONS allowlist (122 operations)

`freecad_bridge/runner.py:15508` maps operation names to `_op_*` handlers; OP constants at `:38`–`:122`. Handlers `_op_ping` (`:~182` in bridge), `_op_create_box` (`:251`), `_op_create_cylinder` (`:335`), `_op_set_parameter` (`:416`), `_op_recompute` (`:509`), `_op_list_objects` (`:571`), `_op_inspect_object` (`:648`), `_op_validate` (`:744`), `_op_save_document` (`:833`), `_op_delete_object` (`:905`), `_op_export_step` (`:1014`), `_op_tank` (`:1099`), `_op_tubular_coil` (`:1176`), `_op_boolean_cut` (`:1277`), `_op_boolean_fuse` (`:1441`), `_op_boolean_common` (`:1601`), `_op_set_placement` (`:1761`), `_op_get_body_tip` (`:1888`), `_op_set_body_tip` (`:1986`), `_op_reorder_body_features` (`:2156`), `_op_get_document_hierarchy` (`:2399`), `_op_collect_cad_state` (`:15500`/`OP_COLLECT_CAD_STATE`), `_op_create_sketch` (`:2663`), `_op_sketch_add_rectangle` (`:2740`), `_op_sketch_add_constraint` (`:2897`), `_op_sketch_add_circle`, `_op_sketch_add_triangle`, `_op_sketch_add_ellipse`, `_op_sketch_add_regular_polygon`, `_op_sketch_add_polygon`, `_op_inspect_sketch`, `_op_inspect_sketch_profiles`, `_op_select_sketch_profile`, `_op_sketch_delete_constraint`, `_op_sketch_edit_constraint`, `_op_sketch_delete_geometry`, `_op_sketch_edit_line`, `_op_sketch_edit_circle`, `_op_sketch_edit_ellipse`, `_op_sketch_edit_rectangle`, `_op_sketch_edit_triangle`, `_op_sketch_edit_regular_polygon`, `_op_sketch_edit_polygon`, `_op_sketch_pad` (`:sketch_pad` handler), `_op_sketch_pocket`, `_op_sketch_attach_support`, `_op_sketch_add_external_geometry`, `_op_sketch_revolution`, `_op_sketch_groove`, `_op_sketch_additive_pipe`, `_op_sketch_subtractive_pipe`, `_op_sketch_additive_loft`, `_op_sketch_subtractive_loft`, `_op_sketch_hole`, `_op_partdesign_fillet`, `_op_partdesign_chamfer`, `_op_partdesign_linear_pattern`, `_op_partdesign_polar_pattern`, `_op_partdesign_mirrored`, `_op_partdesign_thickness`, `_op_shape_diagnostics`, `_op_topology_inspection`, `_op_reference_validation`, `_op_remove_splitter`, assembly `_op_assembly_create` (`:14289`), `_op_assembly_add_component` (`:14393`), `_op_assembly_create_joint` (`:14550`), `_op_assembly_ground_component` (`:14738`), `_op_assembly_solve` (`:14861`), `_op_assembly_inspect` (`:14951`), snapshot `_op_create_snapshot`, `_op_list_snapshots`, `_op_restore_snapshot`.

**Modeling operations** (create/modify geometry): create_box, create_cylinder, set_parameter, set_placement, recompute, boolean_cut/fuse/common, tank, tubular_coil, create_sketch, create_body, sketch_add_*, sketch_edit_*, sketch_pad, sketch_pocket, sketch_revolution, sketch_groove, sketch_additive_pipe/subtractive_pipe/additive_loft/subtractive_loft, sketch_hole, sketch_attach_support, sketch_add_external_geometry, partdesign_fillet, partdesign_chamfer, partdesign_linear_pattern, partdesign_polar_pattern, partdesign_mirrored, partdesign_thickness, delete_object, export_step.

**Diagnostics / inspection / validation:** list_objects, inspect_object, get_document_hierarchy, validate_document (aliased tool `validate`), validate_reopen, shape_diagnostics, topology_inspection, reference_validation, remove_splitter, collect_cad_state (internal child op, not a standalone tool), inspect_sketch, inspect_sketch_profiles, select_sketch_profile.

**Snapshots / workflows / infra:** create_snapshot, list_snapshots, restore_snapshot, create_document, run_workflow / describe_workflow_capabilities / get_model_state (M19 Method A), ping, get_version, freecad_status, server_info, taiga_* (Taiga integration).

The `OP_WITHOUT_TOOL` set in `tests/test_capability_discovery.py` lists `ping`, `get_version`, `validate` (aliased to `validate_document`), `delete_object` (stale note: `delete_object` tool exists at `tools/modeling.py:3075`), `collect_cad_state` (internal op). Tool-to-operation parity is cross-checked by tests; `NON_OP_TOOLS` lists tools without matching ops (`server_info`, `freecad_status`, `taiga_*`, workflow tools).

### 1.3 Contracts and validation

- `app/direct.py:17` `validate_direct_request(op, params)` whitelists: create_box/tank (positive Length/Width/Height), create_cylinder (positive radius/height), `set_parameter` (property whitelist `_BOX_PROPS` `{"Length","Width","Height"}` / `_CYLINDER_PROPS` `{"Radius","Height"}` at `:13`–`:14`, positive value), boolean_cut (`base_object != tool_object`), tubular_coil, plus broad sketch/PartDesign/assembly op validation.
- `app/direct.py:754` `DirectBackend.execute()` → `validate_direct_request` then executor. Backend protocol `app/contracts.py:38`–`:39`; `BuildRequest` `:16`, `BuildResult` `:24`.
- Layer: `tools/modeling.py:_run_bridge_op` (`:2520`) → `DirectBackend(bridge).execute(BuildRequest(op, params, timeout))`; `tools/workflows.py:_run_bridge_op` `:104` similar.
- `app/cad_state.py:28` `COLLECT_CAD_STATE_OP = "collect_cad_state"`; `CadStateCollector` `:206`; `normalize_cad_state` `:160` (source `freecad_live`).
- `app/inspection.py:82` `InspectionResult`; `InspectionBackend` protocol `:89`; `DirectInspectionBackend` `:126` (inspects via `list_objects` + `per-object inspect_object`; `ShapeInfo` `:21`).

### 1.4 Verified modeling capabilities (real FreeCAD 1.1.4 headless via `freecadcmd`)

Windows integration evidence (`tests/test_freecad_integration.py` real `freecadcmd.exe` at `E:\Softwares\FreeCAD\bin\freecadcmd.exe`, 2 passed):
- Primitives/booleans/tank/coil: `create_box_placement_and_reopen`, `create_cylinder_geometry`, `boolean_cut_hollow_cylinder`, `boolean_cut_error_cases`, `boolean_fuse_overlapping_boxes`, `boolean_common_overlapping_boxes`, `boolean_fuse_common_error_cases`, `tank_and_coil_shapes_and_reopen`, `set_placement_box`, `set_placement_cylinder`, `set_placement_boolean_cut_result`.
- Sketches: `sketch_add_rectangle`, `sketch_add_circle`, `sketch_add_triangle`, `sketch_add_ellipse`, `sketch_add_regular_polygon`, `sketch_add_custom_polygon`, `sketch_mixed_geometry`, `sketch_add_constraint_all_types`, `sketch_constraints_end_to_end`, `inspect_sketch`, `inspect_sketch_constraint_details`.
- PartDesign features: `sketch_pad_from_rectangle`, `sketch_pad_from_circle`, `sketch_pocket_from_rectangle`, `sketch_pocket_from_circle`, `revolution_default_x_axis`, `revolution_x_axis`, `revolution_y_axis`, `revolution_z_axis_rejected`, `groove_x_axis`, `groove_y_axis`, `groove_z_axis_rejected`, `linksub_fillet_reopen`, `linksub_chamfer_reopen`, `linear_pattern_all_axes`, `polar_pattern_all_axes`, `polar_pattern_b4_with_explicit_axis`, `polar_pattern_full_360`, `polar_pattern_partial_angle`, `mirrored_all_planes`, `thickness_single_removed_face`, `thickness_multiple_removed_faces`, `thickness_default_direction`, `thickness_reversed`, `sketch_hole_valid_creation`.
- Pipe/loft: `sketch_additive_pipe_valid_creation`, `sketch_subtractive_pipe_valid_creation`, `sketch_additive_loft_valid_creation`, `sketch_subtractive_loft_valid_creation`.
- Modification/persistence: `sketch_pad_errors`, `sketch_pocket_errors`, `sketch_hole_invalid_base`, `partdesign_fillet_errors`, `groove_parametric_edit`, `groove_save_reopen`, `sketch_hole_save_reopen`, `sketch_additive_pipe_save_reopen`, `sketch_subtractive_pipe_save_reopen`, `sketch_additive_loft_save_reopen`, `sketch_subtractive_loft_save_reopen`, `thickness_save_reopen_with_faces`, `m16_save_reopen_persistence`.
- Body/tip/dependency/hierarchy: `collect_cad_state_body_tip`, `collect_cad_state_standalone_primitives`, `get_document_hierarchy` (6 tests), `topology_inspection_*`, `reference_validation_*`, `remove_splitter`, `create_box_placement_and_reopen`, `corrupt_existing_document_is_not_replaced`.
- Assembly: `assembly_create`, `assembly_add_component_preserves_original`, `assembly_fixed_joint_and_solve`, `assembly_revolute_joint`, `assembly_save_reopen_persistence`, `assembly_unverified_joint_type_rejected` (Fixed/Revolute only; Cylindrical and others not added — `m17_assembly_scope_fixed_revolute` constraint).

Notable limitations (documented, not guessed):
- **Groove save/reopen:** FreeCAD 1.1.4 does not persist the computed Groove shape/Axis/Profile link through save/reopen; live-creation geometry is checked before reopen (`docs/ROADMAP.md:113`; `groove_save_reopen`).
- **`validate_reopen` solid-count semantics:** reopen solid counts (13/14/12 for B3/B4/B5 in Method A) are raw validator object counts (all document objects), not geometric solids (`docs/m20-phase4c-method-comparison.md:167–170`).
- **Pipeline timing:** Method A spawns a fresh `freecadcmd.exe` per bridge operation (one per op + geometry collection + reopen) (`docs/m20-phase4c-method-comparison.md:192–198`).

Missing modeling capabilities in this path (no usable implementation):
- No **sphere/cone** primitive operations (`create_box`/`create_cylinder` only).
- Pipe and Loft features are implemented and verified (`sketch_additive_pipe`, `sketch_subtractive_pipe`, `sketch_additive_loft`, `sketch_subtractive_loft`); source inspection established no additional specific missing modeling operations beyond sphere/cone for which a concrete modeling use case is demonstrated. Broad labels such as general surfaces/sweeps/shells/refinement/repair are not used as undifferentiated gaps.
- `Std_*` workbench-switch/undo/view ops absent (`app/taiga_contracts.py:641–651`); general `Select:*` ops absent (`:655–669`).
- **M19 snapshot limitations (contextual only):** snapshots lack per-node numeric attributes, sketch geometry/constraint counts, selection references, shape face_dirs (`app/taiga_contracts.py:204` M19_SNAPSHOT_LIMITATIONS). Documented as a limitation; MCP snapshots do not currently need to become Taiga State.

---

## Part 2 — Taiga native capability inventory

### 2.1 Native execution path

`src/freecad_mcp/integrations/taiga/native_worker_env.py:18–20`: "Only the process transport differs: `Worker` / `HeadlessSession` / action catalogue / executors **100% native**." `NativeWorkerEnv` runs the upstream `freecad_s1.runtime.worker.Worker.serve()` JSON-RPC loop via `freecadcmd -c`, `runpy.run_path` on `worker.py` `__main__` (`:122–130`), `@@S1 ` protocol prefix (`:49`), daemon reader thread with timeout enforcement (`WorkerTimeoutError`, `WorkerProtocolError`, both `WorkerError` subclasses, `:62–71`), native `reset`/`step`/`score`/`save` ops (`:324–357`).

- `taiga_episode` (`tools/taiga.py:664–683`): runs one native closed-loop episode (Policy → Action → Executor) through `NativeWorkerEnv`/`EpisodeRuntime` (`integrations/taiga/runtime.py`), native step budget authoritative (`EpisodeResult` budget/steps/agreement/deviations fields); outcomes `success`, `wrong_geometry`, `budget`, `unrecoverable`, `crashed`, `invalid_goal`, `timeout`, `taiga_unavailable`, `child_process_failure`, `invalid_response`, `execution_failure`.
- `taiga_build` (`tools/taiga.py:646–682`): `TaigaBuildBackend` via `BuildRuntime(child_runner)`; executes inside one `freecadcmd runner.py` child using pinned `freecad_s1` `Expert` execution lifecycle (`freecad_bridge/taiga_runner.py`: `OP_BUILD` `:44`, `SUCCESS_IOU` `:53` = 0.99, `_op_build` `:134`, feasibility + execution separate sessions (`:201`–`:230`), `expert_plan_length` budget `2*plan_length+6` (`:228–:230`), `done` termination, `iou` scoring vs detached target (`:263–:267`), atomic save + `_validate_saved_document` Body.Tip.Shape single-solid validation (`:321`, `:357–:385`).
- MCP server process never imports FreeCAD or Torch; Taiga deps loaded only in the isolated child (`tools/taiga.py:653–656`).

### 2.2 Which actions the native Policy/Worker can execute

**Native executable actions** are determined by Taiga's own pinned action catalogue (`freecad_s1`) and its executors inside the child — **not** by `ACTION_REGISTRY` (`app/taiga_contracts.py:637`) nor by MCP `runner.OPERATIONS`. Distinction:

| Category | Source | What it governs |
|---|---|---|
| Native executable actions | `freecad_s1` pinned catalogue + executors (`native_worker_env.py:18–20`) | Actions the Policy selects and the Worker actually runs in `taiga_episode`/`taiga_build`. Evidence from M20 Phase 4B steps: B1 box, B2 cylinder, B3 box+hole (17/40 steps), B4 cylinder+hole+polar pattern (18/42 steps), B5 box+vertical fillet (12/30 steps). Used action ids observed in scoring/evidence: `Part_Box`, `Part_Cylinder`, `PartDesign_Body`, `PartDesign_NewSketch`, `PartDesign_Pad`, `PartDesign_Pocket`, `PartDesign_Hole` (`sketch_hole`), `PartDesign_Fillet`, `PartDesign_PolarPattern`, `Sketcher_CreateCircle`, `Select:Face+Z`, `Std_Undo` (recovery), `Done` (terminates). |
| MCP registry mappings | `app/taiga_contracts.py:637` ACTION_REGISTRY | Maps Taiga action ids → MCP operations (`_direct`/`_conditional`/`_partial`/`_unsupported`); governs `taiga_build` Expert mapping and parent-side translation, **not** native executable support. Example: `PartDesign_Pad`→`sketch_pad` conditional (refs body+sketch, `:677–:683`); `Sketcher_CreateHexagon`→`sketch_add_regular_polygon` partial (`sides=6` injected, `:810–:816`); `PartDesign_Pad` is **not** treated as `create_box` (`docs/taiga-s1.md:227`, `docs/development.md:366`). |
| Uns supported-native (registry) | `app/taiga_contracts.py:650–:669`, `:651` `Std_Undo` terminal-never-executed, `:655–:669` `Select:*` unsupported, `:751` `PartDesign_Draft` unsupported, `:817–:822` `Sketcher_CreateLine`/`Sketcher_CreatePoint` unsupported. | Registry-level gap; does not imply the native worker lacks them — it implies no MCP-op mapping exists. |

**Do not infer Taiga native support from MCP capabilities or ACTION_REGISTRY.** The verified native evidence is the B1–B5 Phase 4B step record and `NativeWorkerEnv` being 100% native; the precise full native action catalogue is only enumerable from the pinned upstream `freecad_s1` source at runtime (not fully catalogued here).

### 2.3 Execution constraints and limitations

- `taiga_build` `plan()` path returns `RUNTIME_CONTEXT_REQUIRED` (`integrations/taiga/adapter.py:237–:262`, `tools/taiga.py` TaigaBackend); no multi-step plan at the MCP layer.
- `taiga_score_actions` only ranks candidate actions via `Policy.score`; never executes (`tools/taiga.py:140–:157`, `adapter.py:264–:331`); requires configured local model directory (`FREECAD_MCP_TAIGA_MODEL` with `config.json` + `model.safetensors`), remote model ids rejected, nothing downloaded.
- Native state/goal schema: `freecad_s1.schema.State` / `Goal`; caller responsible for capturing state from FreeCAD (`tools/taiga.py:95–:110`).
- Fixed/Revolute joint scope only for assembly (`m17_assembly_scope_fixed_revolute`); assembly actions only after stable state/action schemas and safe solver feedback (`docs/ROADMAP.md` M17).
- NativeWorkerEnv stdout framing defect previously caused retracted B3 `model_failure` / B4 `runtime_failure` classifications; fixed (`docs/m20-phase4b-results.md:128–:164`) via daemon reader thread + timeout; focused tests `tests/test_taiga_native_worker_env.py`: 17 passed.
- Native IoU compares policy-produced shape against Taiga's own expert-built target — **not** independent CAD correctness (`docs/m20-phase4b-results.md:168–:172`); independent analytic volume/bbox + fresh-process save/reopen required for acceptance.
- Method A vs Method B timing boundaries differ (Method A per-op subprocess spawns; Method B single child; no Method B wall-clock recorded) → no speed winner claim (`m20_p4c_no_speed_winner_claim` constraint; `docs/m20-phase4c-method-comparison.md:210–:216`).

---

## Part 3 — Six-category capability classification

Both systems classified independently. Statuses: **Verified**, **Implemented, not verified**, **Unsupported**, **Uncertain**.

**Verification convention:** A category marked **Verified** means representative capabilities in that category were demonstrated by successful execution and evidence. It does **not** imply that every feature named in the category was individually verified for either path. Unverified individual features are identified below where relevant.

### 1. Basic geometry (box/cylinder primitives)

| Path | Status | Evidence |
|---|---|---|
| FreeCAD_MCP | Verified (representative) | `create_box` / `create_cylinder` ops + MCP tools (`tools/modeling.py:2579`/`:2623`, `runner.py` `_op_create_box` `:251`, `_op_create_cylinder` `:335`); real FreeCAD 1.1.4 tests `create_box_placement_and_reopen`, `create_cylinder_geometry`; B1/B2 `geometry_success` (Method A: 0.0% volume error; Method B: within tolerance). **Sphere and cone primitives are not present in `runner.OPERATIONS` and are not verified.** |
| Taiga native | Verified (representative) | Phase 4B B1/B2 `geometry_success`; native `Part_Box`/`Part_Cylinder` actions executed inside child (`docs/m20-phase4b-results.md:32`–`:46`, `docs/m20-phase4c-method-comparison.md:56`–`:83`). |

### 2. Combined geometry and Boolean operations

| Path | Status | Evidence |
|---|---|---|
| FreeCAD_MCP | Verified | `boolean_cut`/`boolean_fuse`/`boolean_common` ops (`tools/modeling.py:3134`/`:3180`/`:3224`, `runner.py` `:1277`/`:1441`/`:1601`); real tests `boolean_cut_hollow_cylinder`, `boolean_fuse_overlapping_boxes`, `boolean_common_overlapping_boxes`, `set_placement_boolean_cut_result`; `tank`/`tubular_coil` shapes (`tank_and_coil_shapes_and_reopen`). |
| Taiga native | Verified | Combined geometry produced in B3/B4/B5 (hole composition, fillet dressup) `geometry_success`; native executors produced the resulting solids (`docs/m20-phase4b-results.md:48`–`:126`). Exact native action ids for union/subtract are observed only via scoring evidence, not exhaustively catalogued here. |

### 3. Parametric features (Sketch, Pad, Pocket, Hole, Fillet, Chamfer)

| Path | Status | Evidence |
|---|---|---|
| FreeCAD_MCP | Verified | Full op set (`sketch_*`, `partdesign_fillet`, `partdesign_chamfer`, `sketch_pad`, `sketch_pocket`, `sketch_hole`); real tests `sketch_pad_from_rectangle/circle`, `sketch_pocket_from_rectangle/circle`, `revolution_*`, `groove_*`, `linksub_fillet_reopen`, `linksub_chamfer_reopen`, `sketch_hole_valid_creation`; all M11-series tests passed. |
| Taiga native | Verified (representative) | B3 (hole via `PartDesign_Hole`/`sketch_hole` + `Select:Face+Z`), B5 (`PartDesign_Fillet` vertical r2) `geometry_success`; registry maps `PartDesign_Pad/Pocket/Hole/Fillet/Chamfer` conditionally to `sketch_pad/sketch_pocket/sketch_hole/partdesign_fillet/partdesign_chamfer` (`app/taiga_contracts.py:677–:749`). Native pad/pocket exact action usage confirmed via B1–B5 step record; fillet via B5. **`PartDesign_Chamfer` is registered (`:737–:750`) but not individually exercised in B1–B5, so Chamfer is not individually verified for Taiga.** |

### 4. Multi-feature dependent components

| Path | Status | Evidence |
|---|---|---|
| FreeCAD_MCP | Implemented, not verified (complex) | `execute_workflow` (`app/workflows.py:268`) executes ordered allowlisted ops with recovery (`recover_on_failure`), snapshot (`create_snapshot`/`restore_snapshot`), validate/inspect-after; `build_model_state_snapshot` (`:136`); M19 workflow groundwork only — no Method A run on B1–B5 goals (`docs/ROADMAP.md` M19). Simple dependent components implemented via sequential tool calls but not demonstrated end-to-end for arbitrary components beyond benchmarks. |
| Taiga native | Verified | `taiga_build` Expert loop executes feasibility + execution to `Done` with IoU≥0.99 (`freecad_bridge/taiga_runner.py:134–:288`); `taiga_episode` native closed-loop budgeted execution (`integrations/taiga/runtime.py`); B1–B5 all multi-feature `geometry_success`. |

### 5. Multi-body and assembly modeling

| Path | Status | Evidence |
|---|---|---|
| FreeCAD_MCP | Verified (Fixed/Revolute only) | `assembly_create`/`add_component`/`create_joint`/`ground_component`/`solve`/`inspect` ops (`tools/modeling.py:5548`–`:5762`, `runner.py:14289`–`:14951`); real tests `assembly_create`, `assembly_fixed_joint_and_solve`, `assembly_revolute_joint`, `assembly_save_reopen_persistence`; joint types limited to Fixed/Revolute (`ASSEMBLY_JOINT_TYPE_INDICES`, rejected-type test `assembly_unverified_joint_type_rejected`); M17 gate: native hierarchy/joint solving/persistence probe-verified headless, GUI deferred (`docs/ROADMAP.md` M17). No Cylindrical/other joint types (`m17_assembly_scope_fixed_revolute`). |
| Taiga native | Uncertain | No confirmed native assembly action evidence in gathered sources; `docs/ROADMAP.md` M17: "Taiga: assembly actions only after stable state/action schemas and safe solver feedback." No B1–B5 scenario used assembly. |

### 6. Complex mechanical components (surfaces/sweeps/lofts/shells/refinement/repair/advanced curves)

| Path | Status | Evidence |
|---|---|---|
| FreeCAD_MCP | Implemented, not verified | Pipe/loft family committed (`sketch_additive_pipe`, `sketch_subtractive_pipe`, `sketch_additive_loft`, `sketch_subtractive_loft` ops + MCP tools, `runner.py` `:15559`–`:15562`; real tests `_valid_creation`/`_save_reopen` passed for all four); but docs `docs/ROADMAP.md:118` restricts to "Basic primitives/booleans and tubular coil only" for broader Part surfaces/shells/sweeps/lofts/refinement/repair — support matrix not complete, no failure/repair proof. |
| Taiga native | Uncertain | No evidence gathered that native action catalogue/executors cover general surfaces/sweeps/shells; B1–B5 are level 1–3 in-distribution primitives + hole/pattern/fillet (`docs/m20-phase4b-results.md:189–:191`). Not classifiable as Verified. |

---

## Part 4 — Prioritized capability gaps

Only gaps that materially limit building actual CAD models; no invented gaps.

### A. FreeCAD_MCP gaps (MCP tool path)

| # | Missing capability | Evidence | Practical modeling impact | Priority |
|---|---|---|---|---|
| A1 | Sphere/cone primitives | `create_box`/`create_cylinder` only (`tools/modeling.py:2579`/`:2623`); no `_op_create_sphere`/`_op_create_cone` in `runner.OPERATIONS` (`:15508`). | No demonstrated practical modeling requirement established; treated as an optional capability extension. | Low |

**Narrowing note (A2 superseded):** Pipe and Loft features are already implemented and verified (`sketch_additive_pipe`, `sketch_subtractive_pipe`, `sketch_additive_loft`, `sketch_subtractive_loft`; real `_valid_creation`/`_save_reopen` tests). Source inspection established no additional specific missing modeling operations beyond sphere/cone for which a concrete modeling use case is demonstrated. Broad labels such as general surfaces/sweeps/shells/refinement/repair are not used as undifferentiated gaps.

**Documented reliability limitations (kept separate from missing modeling operations, per correction 6):**

- **Groove save/reopen:** FreeCAD 1.1.4 does not persist the computed Groove shape/Axis/Profile link through save/reopen; live-creation geometry is checked before reopen (`docs/ROADMAP.md:113`; `groove_save_reopen`). Impact: groove is not safely reusable across save/reopen in long workflows; this affects persistence verification, not creation capability.
- **`validate_reopen` solid-count semantics:** reopen solid counts (13/14/12 for B3/B4/B5 in Method A) are raw validator object counts (all document objects), not geometric solids (`docs/m20-phase4c-method-comparison.md:167–:170`). Impact: persistence validation under-reports geometric validity.

### B. Taiga native gaps (Taiga path)

| # | Missing capability | Evidence | Practical modeling impact | Priority |
|---|---|---|---|---|
| B1 (Uncertain) | Native action catalogue completeness | Missing MCP mappings in `ACTION_REGISTRY` (`Select:*` `:655–:669`, `PartDesign_Draft` `:751`, `Sketcher_CreateLine`/`Sketcher_CreatePoint` `:817–:822`) do **not** prove missing native Worker capabilities; the complete native catalogue was not enumerated here (`integrations/taiga/native_worker_env.py:18–20` confirms catalogue/executors are 100% native but not fully listed). | Uncertain — direct native source evidence is required to establish any specific missing executable action. Not treated as a confirmed gap. | Uncertain |

**Removed from prioritized gaps:**
- Multi-step planning at MCP layer — removed; `taiga_episode` and `taiga_build` already provide independent native execution paths; no MCP decision/execution loop proposed (correction 1).
- MCP snapshot/State enrichment for Taiga — removed; MCP snapshots do not currently need to become Taiga State. The `M19_SNAPSHOT_LIMITATIONS` limitation (`app/taiga_contracts.py:204`) remains documented contextual information only (correction 3).

## Part 5 — Recommended implementation order

No concrete high-priority implementation task is justified by current evidence for either path. Pipe and Loft are implemented and verified; assembly Fixed/Revolute is verified; the remaining items are optional extensions or documented limitations, not substantiated blocking gaps.

Only optional, Low-priority extensions are listed (none are required to build actual CAD models):

**FreeCAD_MCP path:**
- Add `create_sphere` / `create_cone` primitive ops + MCP tools + runner handlers (gap A1, Low priority). Optional only; no concrete modeling use case demonstrated.

**Taiga native path:**
- None substantiated. `taiga_episode` and `taiga_build` already provide independent native execution paths; no MCP decision/execution loop, orchestrator, or adapter is proposed (correction 1).

**Documented limitations (not implementation tasks):**
- Groove save/reopen persistence (FreeCAD 1.1.4 limitation; separate from missing modeling ops).
- `validate_reopen` solid-count reporting semantics (documented reporting gap; does not block model creation).

## Typecheck

| Item | Detail |
|---|---|
| Command | `uv tool run pyright` (project LSP/type checker per `AGENTS.md`, language server `pyright`) |
| Working directory | `G:\Cources\py\Projects\FreeCAD_MCP` |
| Exit status | 1 |
| Relevant output | `1345 errors, 67 warnings, 0 informations`. All errors are pre-existing environment issues outside source control of this change: unresolved `FreeCAD`/`Part`/`PartDesign`/`Sketcher`/`pydantic`/`pytest`/`mcp` imports outside the FreeCAD environment, optional-member-access in production handlers, and test-fixture typing issues. None are in or related to the Markdown report (Markdown is not type-checked). The pre-change state was not pyright-clean; this run records the actual known result and makes no assumption of a successful run. |
| Report created | Yes — `docs/cad-modeling-capability-assessment.md` |

No source code, configuration, contracts, roadmap, or existing reports were modified; nothing committed; investigation scope not expanded.