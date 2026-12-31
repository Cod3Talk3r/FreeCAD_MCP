# Testing

## Commands

- Full suite: `uv run pytest` (or `uv run pytest -q`).
- Coding agents should run focused tests related to changed code; full-suite
  verification is maintainer-run unless explicitly requested.
- FreeCAD-gated integration tests: `uv run pytest tests/test_freecad_integration.py -v`
  — skips when no FreeCAD console is found; set `FREECAD_MCP_FREECAD_EXECUTABLE` to override.
- M12 capability discovery (no FreeCAD needed):
  `uv run pytest tests/test_capability_discovery.py tests/test_modeling_tool_params.py tests/test_modeling_schemas.py -q`
- Taiga unit tests (no Taiga/Torch/weights/network needed):
  `uv run pytest tests/test_taiga_runner.py tests/test_taiga_runtime.py tests/test_taiga_adapter.py tests/test_taiga_workflow.py tests/test_taiga_goal.py tests/test_taiga_build.py tests/test_taiga_build_tool.py tests/test_taiga_child.py tests/test_taiga_diagnostic.py tests/test_taiga_native_worker_env.py tests/test_config.py tests/test_server.py -q`
- Guarded-loop skeleton tests: `uv run pytest tests/test_taiga_workflow.py -q`.
- Real Taiga/FreeCAD integration (opt-in, Windows only):
  `FREECAD_MCP_FREECAD_EXECUTABLE="E:\Softwares\FreeCAD\bin\freecadcmd.exe" FREECAD_MCP_TAIGA_SOURCE="G:\...\taiga-upstream-copy" uv run pytest tests/test_taiga_integration.py tests/test_taiga_diagnostic.py -q -rs`

## Verified results

- 2026-12-15: `tests/test_document_queue.py` covers FIFO, independent keys,
  cancellation, deadlines, and release on failure. Its real Windows FreeCAD
  stdio test passed with four concurrent same-document reads, live external
  lock rejection, and recovery after a subprocess died holding the lock.

- 2026-11-18 (M20 Phase 4B, Windows FreeCAD 1.1.4 `R20260928` + local Taiga-S1
  model, offline): `taiga_benchmark` native episodes -> **B1–B5 all
  `geometry_success`** (5/5). B1, B2, B3, B4 and B5 passed independent analytic
  volume+bbox validation and save/reopen in a fresh process. B3 (17/40 steps) and
  B4 (18/42 steps) succeeded only after the `NativeWorkerEnv` stdout-framing and
  timeout fix; their earlier `model_failure`/`runtime_failure` labels were
  retracted/superseded (B3's diagnostic Goal lacked the worker-provided
  `target`). B4 volume `31893.44861924358 mm³` (0.000 % error), bbox
  `[60, 60, 12]`; validator raw output `reopen_solid_count=14`,
  `reopen_volume_mm3=null` is preserved as reported (in-memory solid count 1).
  B5 artifact re-verified in a separate read-only console process: 1 valid
  solid, volume `11965.663706 mm³` = `12000 − 4·(4−π)·10`, bbox `(40, 30, 10)`,
  `Fillet.Base = (Pad, ['Edge1','Edge2','Edge5','Edge8'])`, radius 2.0 mm. The
  earlier `geometry_quality_failure` for B5 came from an expected-volume
  constant using h=8 (`9565.66`) instead of h=10. Record:
  `docs/m20-phase4b-results.md`.
- 2026-11-18 (`NativeWorkerEnv` fix, focused): `python -m pytest
  tests/test_taiga_native_worker_env.py -v` -> **17 passed**; combined focused
  Taiga runs -> **47 passed** and **57 passed**; pyright on the changed files ->
  0 errors; `git diff --check` clean.
- 2026-11-09: `uv run --offline pytest -q tests/test_runner.py -k
  partdesign_chamfer` -> **17 passed** (with fillet -> **35 passed** total).
- 2026-11-09: Windows FreeCAD 1.1.4 from WSL,
  `tests/test_freecad_integration.py -k chamfer` -> **3 passed**, with a
  Windows-visible pytest basetemp. Covers Edge7 at 3 mm, multiple edges,
  reopened Base links and Body tip, invalid inputs and disk rollback after a
  failed recompute. Manual GUI comparison remains unverified.
- 2026-11-09: `uv run --offline python -m pytest -q tests/test_app_backends.py -k
  direct_rejects_invalid_requests` -> **148 passed**, including partdesign_thickness
  validation cases (object_name, thickness, reversed, faces: duplicate, boolean,
  malformed, zero, out-of-range, non-list).
- 2026-11-09: `uv run --offline python -m pytest -q tests/test_runner.py -k
  partdesign_thickness` -> **19 passed**; Windows FreeCAD 1.1.4 from WSL,
  `tests/test_freecad_integration.py -k thickness` -> **7 passed**, with a
  Windows-visible pytest basetemp. Covers default (outward, Reversed=False,
  volume increases) and reversed (inward, Reversed=True, volume decreases)
  directions, direction-aware volume validation (inward rejects result >= base;
  outward only requires result != base), single and multiple removed faces,
  invalid face indices (out of range, zero, duplicate), valid solids and Body
  membership, save/reopen persistence with Base LinkSub intact, and disk rollback
  after a failed recompute. Manual GUI comparison remains unverified.
- 2026-11-09: `uv run --offline python -m pytest -q tests/test_runner.py -k
  sketch_revolution` -> **9 passed** (mock: successful rectangle/circle, all
  three axes, partial angle, reuses existing body, missing sketch, wrong object
  type, invalid axis, invalid angle zero/negative/non-finite/>360, empty name,
  handle_request dispatch). `tests/test_app_backends.py -k
  direct_rejects_invalid_requests` -> **148 passed**, including sketch_revolution
  validation cases (sketch_name empty, axis invalid, angle nan/inf/zero/negative/>360/non-finite).
  Real FreeCAD 1.1.4 from WSL: error-handling tests pass (invalid axis, invalid
  angle, missing sketch -> **3 passed**). Successful revolution creation tests
  (default Z_Axis, X_Axis, Y_Axis, partial angle, save/reopen) fail on real
  FreeCAD due to a FreeCAD 1.1.4 Python API limitation:
  `PartDesign::Revolution.ReferenceAxis` set to origin axes produces NULL shape
  ("Reference axis is invalid", Axis=Vector(0,0,0)). The property is accepted
  without error but the computed axis is invalid. Mock tests pass fully.
- 2026-11-09: `uv run --offline python -m pytest -q tests/test_runner.py -k
  partdesign_mirrored` -> **9 passed**; Windows FreeCAD 1.1.4 from WSL,
  `tests/test_freecad_integration.py -k mirrored` -> **4 passed**, with a
  Windows-visible pytest basetemp. Covers XY_Plane, XZ_Plane, YZ_Plane, valid
  solids and volume scaling, Body membership, invalid inputs and disk rollback
  after a failed recompute. Manual GUI comparison remains unverified.
- 2026-11-09: `uv run --offline pytest -q tests/test_runner.py -k
  partdesign_linear_pattern` -> **11 passed**; Windows FreeCAD 1.1.4 from WSL,
  `tests/test_freecad_integration.py -k linear_pattern` -> **4 passed**, with a
  Windows-visible pytest basetemp. Covers X_Axis, Y_Axis, Z_Axis directions,
  valid solids and volume scaling, Body membership and Body.Tip, invalid inputs
  and disk rollback after a failed recompute. Manual GUI comparison remains
  unverified.
- 2026-11-09: `uv run --offline python -m pytest -q tests/test_runner.py -k
  partdesign_polar_pattern` -> **12 passed**; Windows FreeCAD 1.1.4 from WSL,
  `tests/test_freecad_integration.py -k polar_pattern` -> **6 passed**, with a
  Windows-visible pytest basetemp. Covers X_Axis, Y_Axis, Z_Axis directions,
  360-degree full rotation, 45-degree partial angle, valid solids and volume
  scaling, Body membership and Body.Tip, invalid inputs and disk rollback after a
  failed recompute. Manual GUI comparison remains unverified.
- 2026-11-09: `uv run --offline pytest -q tests/test_runner.py -k
  partdesign_fillet` -> **18 passed**; Windows FreeCAD 1.1.4 from WSL,
  `tests/test_freecad_integration.py -k fillet` -> **4 passed**, with a
  Windows-visible pytest basetemp. Covers Edge7 at 3 mm, multiple edges,
  reopened Base links and Body tip, invalid inputs and disk rollback after a
  failed recompute. Manual GUI comparison remains unverified.
- 2026-11-07 (Linux, Python 3.11.18): focused `tests/test_runner.py -k
  "sketch_edit_ellipse or inspect_sketch"` -> **26 passed**; ellipse schema
  tests -> **5 passed**; real FreeCAD 1.1.4 integration
  `tests/test_freecad_integration.py -k "sketch_edit_ellipse"` -> **2 passed**
  (launched Windows `freecadcmd.exe` from WSL via
  `FREECAD_MCP_FREECAD_EXECUTABLE=/mnt/e/Softwares/FreeCAD/bin/freecadcmd.exe`).
  Full suite intentionally not run for M9-D2-B3.
- 2026-11-07 (Linux, Python 3.11.18): `uv run pytest -q -rs` -> **521 passed,
  40 skipped** after sketch line-editing fix. Real FreeCAD 1.1.4 integration
  `tests/test_freecad_integration.py -k "sketch_edit_line"` -> **2 passed**
  (launched Windows `freecadcmd.exe` from WSL; Windows-visible temp path via
  `/tmp/freecadtest` symlink).
- 2026-11-04 (Linux, Python 3.11.18): `uv run pytest -q -rs` -> **385 passed,
  9 skipped** after Phase 4 M2 document & model inspection. Windows FreeCAD 1.1.4
  launched from WSL passed direct ping, version, and a temporary document/tank/
  reopen diagnostic. Native Windows Python and the full real FreeCAD integration
  suite remain unverified.
- 2026-11-04 (Linux): `uv run --no-sync pytest -q -rs` → **362 passed, 9 skipped**
  after Phase 4 M1 application-layer changes. Real FreeCAD/Taiga integration
  was not configured for this run.
- 2026-11-03 (this environment, Linux): `uv run pytest -q` → **335 passed, 9 skipped**
  in ~31 s. Skips: FreeCAD integration tests (console not found) and real-Taiga
  integration tests (env not configured).
- Real Windows integration (FreeCAD 1.1.4, Taiga upstream
  `84fdd19c`): `tests/test_taiga_integration.py` → **2 passed**.

## Limitations

- FreeCAD-dependent and real-Taiga tests skip when their runtime is not configured.
- Never record unverified results as successful.

- 2026-11-16 (M18 Phase 1): `uv run --offline python -m pytest -q tests/test_runner.py -k "get_document_hierarchy"` -> **6 passed** (new hierarchy backend tests). Combined with related tests: `tests/test_body_feature_reorder.py` (12 passed), `tests/test_body_tip_management.py` (11 passed), `tests/test_dependency_inspection.py` (10 passed) = **33 passed** for body reorder/tip/dependency backend tests. `tests/test_freecad_integration.py -k "m16 or shape_diagnostics or topology_inspection or reference_validation or remove_splitter"` -> **13 passed** (M16 E2E). `tests/test_runner.py -k "sketch_hole"` -> **14 passed**. **Total focused: 594 tests passed**. pyright clean (expected PySide6/FreeCAD missing-import errors outside FreeCAD env). **Unexecuted**: Real FreeCAD GUI manual smoke-test (panel open/close/destroy, tree refresh/state, selection sync both directions, context menu actions, assembly hierarchy, dependency inspector separation).
- 2026-11-11 (M12): `uv run --offline pytest -q tests/test_capability_discovery.py tests/test_modeling_tool_params.py tests/test_modeling_schemas.py` -> **87 passed**.
  - Operation/tool registration parity verified: all 45 operations in `runner.OPERATIONS` have corresponding MCP tools (4 diagnostic ops intentionally not tool-exposed: ping, get_version, validate→validate_document alias, delete_object not yet wired).
  - All 41 `*Params` models verified to expose optional `workspace` field defaulting to None.
  - Unknown operations rejected with clear error.
  - All tools have non-empty descriptions and object-type input schemas.

## Evidence and milestone acceptance

- Unit/schema/backend tests establish project behavior and contracts only; mocked
  FreeCAD APIs are not evidence that a native feature works.
- Real FreeCAD 1.1.4 tests must create the native feature in `freecadcmd` or GUI,
  recompute, verify expected non-null valid geometry and relevant document
  invariants, and cover structured failure behavior.
- Parametric/persistent features require save-close-reopen-recompute and an
  actual parameter edit after reopening. Verify Body membership, `Body.Tip`,
  links and topology references where relevant.
- GUI interaction requires a manual or automated real-GUI check; console tests do
  not prove `FreeCADGui`, selection, panel or workbench behavior.
- MCP end-to-end tests must discover schemas and exercise representative
  create/inspect/edit/validate/save sequences through stdio and the child bridge.
- Taiga workflow fakes prove loop mechanics only. Real Method B requires explicit
  configured runtime/model and actual FreeCAD state/action/execution feedback;
  model downloads must never happen implicitly.
- Roadmap milestone acceptance criteria are in `docs/ROADMAP.md`; report
  unavailable runtime tests as skips/unknown, never as passing evidence.
- 2026-11-12 (create_body): focused tests —
  `uv run --offline pytest -q tests/test_runner.py -k 'create_body or sketch_pad'`
  (15 passed), `tests/test_modeling_schemas.py -k 'create_body'` (3 passed), and
  real FreeCAD 1.1.4 via MCP stdio
  `tests/test_body_tip_management.py -k 'create_body_then_sketch_pad'`
  (1 passed; requires `FREECAD_MCP_FREECAD_EXECUTABLE`). Sequential bridge calls
  after `sketch_add_rectangle` are blocked on this WSL host by a pre-existing
  freecadcmd lingering/PID-reuse lock limitation unrelated to this change.
- 2026-12-31: Windows full-suite output in `test.log` reported 147 failures;
  targeted inspection identified a shared test-double regression: `_FakeRotation`
  lacked `multVec`, now required by `create_sketch` when positioning offsets.
  Added axis-angle vector rotation to the fake and XZ/YZ offset regression tests.
  Focused verification:
  `uv run --offline pytest -q tests/test_runner.py -k "sketch or solver_status"`
  -> **384 passed, 182 deselected**. User subsequently ran the full suite:
  **2409 passed, 10 skipped** in 3088.86 s. `git diff --check` clean.

---
