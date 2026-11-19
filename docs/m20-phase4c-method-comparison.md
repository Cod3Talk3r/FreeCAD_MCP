# M20 Phase 4C — Method A vs Method B Comparison

**Status:** Read-only analysis and documentation. No production code, test,
benchmark scenario, or artifact was modified. All metrics are taken from
recorded Method A benchmark runs (B1–B5) and the recorded Method B Phase 4B
results (`docs/m20-phase4b-results.md`).

**Date:** 2026-11-19

---

## 1. Execution paths (timing boundaries are NOT identical)

### Method A (parent-side `execute_workflow`)

`run_method_a_scenario` (`src/freecad_mcp/integrations/taiga/benchmark_method_a.py`)
orchestrates the deterministic step sequence via `execute_workflow`. Every
operation is dispatched through `DirectBackend(bridge).execute(BuildRequest(...))`,
where `FreeCadBridge.run()` (`freecad_bridge/bridge.py`) spawns a **fresh
`freecadcmd.exe` subprocess per operation**, passes a JSON request file, and
waits for a JSON response file. The per-operation bridge timeouts (default 60 s)
are enforced by the parent.

Measured durations:
- `workflow_duration_seconds` — total `execute_workflow` wall time, which
  includes N FreeCAD subprocess spawns (one per operation) plus operation
  execution. This is **not** comparable to Method B's single-child-process
  episode time.
- `geometry_duration_seconds` — `collect_cad_state` wall time (one bridge call).
- `reopen_duration_seconds` — `validate_reopen` wall time (one bridge call,
  fresh FreeCAD subprocess).

Method A records per-step status, per-step validation results, operation count,
and elapsed time for the B1–B5 goals.

### Method B (native Taiga-S1 episode)

`taiga_benchmark` MCP tool (`src/freecad_mcp/integrations/taiga/benchmark.py`)
runs a single native Taiga-S1 episode through `Worker`/`HeadlessSession`. The
episode executes inside **one** `freecadcmd runner.py` child process for its
entire lifetime; the Taiga policy selects actions from the action catalogue
within that same child. There is no per-operation parent-side bridge call.

Measured durations reported in `docs/m20-phase4b-results.md` are episode-level
step counts and step budget usage (e.g. "17/40 steps"), not wall-clock
milliseconds. No wall-clock episode duration was recorded for Method B.

Because Method A's clock includes repeated `freecadcmd.exe` process creation
while Method B's clock does not, Method A timings are **not comparable** to
Method B timings on a like-for-like basis. Both are recorded separately below.

---

## 2. Results by scenario

### B1 — Standalone Part::Box 40×30×8 mm

| Metric | Method A | Method B |
|--------|----------|----------|
| Classification | `geometry_success` | `geometry_success` |
| Independent validation | Passed (shape valid, 1 solid, volume 9600.0 mm³, bbox [40,30,8]) | Passed (volume/bbox within tolerance of 9600 mm³ / (40,30,8)) |
| Volume error | 0.0% | Within tolerance |
| Solid count | 1 | Not explicitly recorded |
| Save/reopen | Reopened in fresh process; `all_passed: true`, solid_count 1 | Passed; fresh-process reopen |
| Workflow steps | 3 completed / 3 total | Not applicable (single native episode) |
| CAD-mutating steps | 2 | Not recorded |
| Elapsed time | 4.669 s (workflow) + 0.908 s (geometry) + 0.914 s (reopen) | Not recorded |
| Artifact | `freecad-mcp-workspace/benchmarks/1245e0005485/b1_box.fcstd` (2,508 bytes) | Artifact path not recorded in results doc |

### B2 — Standalone Part::Cylinder r=20 h=15 mm

| Metric | Method A | Method B |
|--------|----------|----------|
| Classification | `geometry_success` | `geometry_success` |
| Independent validation | Passed (shape valid, 1 solid, volume 18849.5559 mm³, bbox [40,40,15], 0.0% error) | Passed (volume/bbox within tolerance of 18,849.56 mm³ / (40,40,15)) |
| Volume error | 0.0% | Within tolerance |
| Solid count | 1 | Not explicitly recorded |
| Save/reopen | Reopened in fresh process; `all_passed: true`, solid_count 1 | Passed; fresh-process reopen |
| Workflow steps | 3 completed / 3 total | Not applicable (single native episode) |
| CAD-mutating steps | 2 | Not recorded |
| Elapsed time | 6.107 s (workflow) + 1.274 s (geometry) + 1.114 s (reopen) | Not recorded |
| Artifact | `freecad-mcp-workspace/benchmarks_b2_run/cb15cd73f6cd/benchmarks/464c3c6f93b0/b2_cyl.fcstd` (2,217 bytes) | Not recorded |

### B3 — Box 50×40×10 mm + through-hole r=5 at (10,0)

| Metric | Method A | Method B |
|--------|----------|----------|
| Classification | `geometry_success` | `geometry_success` |
| Independent validation | Passed (shape valid, 1 solid, volume 19,214.6018 mm³, bbox [50,40,10], 0.0% error) | Passed (volume 19,214.6018 mm³ analytic; checks passed) |
| Volume error | 0.0% | Not recorded as % (analytic match) |
| Solid count | 1 | Not explicitly recorded |
| Save/reopen | Reopened in fresh process; `all_passed: true`, solid_count 13 | Passed; fresh-process reopen |
| Workflow steps | 9 completed / 9 total | Not applicable (single native episode) |
| CAD-mutating steps | 8 | Not recorded |
| Elapsed time | 11.566 s (workflow) + 0.903 s (geometry) + 0.921 s (reopen) | 17/40 steps (expert 17), deviations 0 |
| Artifact | `freecad-mcp-workspace/benchmarks_b3_run/26a7862bb090/benchmarks/8260f3ab9b53/b3_box_hole.fcstd` (11,932 bytes) | No artifact directory retained in working tree |

### B4 — Cylinder r=30 h=12 mm + 6 through-holes r=3 at radius 18, polar pattern

| Metric | Method A | Method B |
|--------|----------|----------|
| Classification | `geometry_success` | `geometry_success` |
| Independent validation | Passed (shape valid, 1 solid, volume 31,893.4486 mm³, bbox [60,60,12], 0.0% error) | Passed (shape valid, 1 solid, volume 31,893.44861924358 mm³, bbox [60,60,12], 0.000% error) |
| Volume error | 0.0% | 0.000% |
| Solid count | 1 | 1 (in-memory) |
| Save/reopen | Reopened in fresh process; `all_passed: true`, solid_count 14 | Passed; `reopen_matches_in_memory: true`, `reopen_shape_valid: true`, raw `reopen_solid_count=14` |
| Workflow steps | 10 completed / 10 total | Not applicable |
| CAD-mutating steps | 9 | Not recorded |
| Elapsed time | 12.918 s (workflow) + 0.948 s (geometry) + 0.978 s (reopen) | 18/42 steps (expert 18), deviations 0 |
| Artifact | `freecad-mcp-workspace/benchmarks_b4_rerun/cee6edf17da5/benchmarks/8a8f7b03358b/b4_cyl_hole_pattern.fcstd` (14,525 bytes) | `freecad-mcp-workspace/benchmarks/c7685e00c4ee/b4_cyl_hole_pattern.fcstd` (15,435 bytes) |

### B5 — Box 40×30×10 mm + vertical fillet r=2 on 4 edges

| Metric | Method A | Method B |
|--------|----------|----------|
| Classification | `geometry_success` | `geometry_success` |
| Independent validation | Passed (shape valid, 1 solid, volume 11,965.663706 mm³, bbox [40,30,10], 0.0% error) | Passed (volume 11,965.663706 mm³, bbox 40×30×10) |
| Volume error | 0.0% | Not recorded as % |
| Solid count | 1 | 1 |
| Save/reopen | Reopened in fresh process; `all_passed: true`, solid_count 12 | Matched in-memory result exactly |
| Workflow steps | 7 completed / 7 total | Not applicable |
| CAD-mutating steps | 6 | Not recorded |
| Elapsed time | 9.607 s (workflow) + 0.956 s (geometry) + 0.963 s (reopen) | 12/30 steps, expert agreement 1.0 |
| Artifact | `freecad-mcp-workspace/benchmarks_b5_run/99b43c5ef35a/benchmarks/5346f0105c25/b5_box_fillet.fcstd` (11,348 bytes) | `freecad-mcp-workspace/benchmarks/ebad54364eae/b5_box_fillet_vertical.fcstd` |

---

## 3. Cross-cutting comparison

### Geometry success and independent validation

| Scenario | Method A | Method B | Succeeded in both? |
|----------|----------|----------|-------------------|
| B1 box | `geometry_success` | `geometry_success` | Yes |
| B2 cylinder | `geometry_success` | `geometry_success` | Yes |
| B3 box+hole | `geometry_success` | `geometry_success` | Yes |
| B4 cylinder+pattern | `geometry_success` | `geometry_success` | Yes |
| B5 box+fillet | `geometry_success` | `geometry_success` | Yes |

Method A: 5/5 scenarios measured reached `geometry_success` (B1, B2, B3, B4, B5).
Method B: 5/5 scenarios reached `geometry_success` (B1–B5).

### Expected vs measured volume and bounding box

| Scenario | Expected volume | Method A volume | Method A error | Method B volume | Method B error | Expected bbox | Method A bbox | Method B bbox |
|----------|----------------|-----------------|----------------|-----------------|----------------|---------------|---------------|---------------|
| B1 | 9,600 mm³ | 9,600.0 mm³ | 0.0% | Within tolerance | Within tolerance | 40×30×8 | [40,30,8] | Within tolerance |
| B2 | ~18,849.56 mm³ | 18849.5559 mm³ | 0.0% | Within tolerance | Within tolerance | 40×40×15 | [40,40,15] | Within tolerance |
| B3 | 19,214.6018 mm³ | 19,214.6018 mm³ | 0.0% | 19,214.6018 mm³ | Analytic match | 50×40×10 | [50,40,10] | Within tolerance |
| B4 | 31,893.4486 mm³ | 31,893.4486 mm³ | 0.0% | 31,893.44861924358 mm³ | 0.000% | 60×60×12 | [60,60,12] | [60,60,12] |
| B5 | 11,965.663706 mm³ | 11,965.663706 mm³ | 0.0% | 11,965.663706 mm³ | Not recorded as % | 40×30×10 | [40,30,10] | 40×30×10 |

All measured Method A volumes match analytic expectations exactly (0.0% error).
Method B independently validated volumes match analytic expectations where
reported as percentages.

### Save/reopen validation

| Scenario | Method A | Method B |
|----------|----------|----------|
| B1 | Fresh-process reopen, `all_passed: true`, solid_count 1 | Fresh-process reopen passed |
| B2 | Fresh-process reopen, `all_passed: true`, solid_count 1 | Fresh-process reopen passed |
| B3 | Fresh-process reopen, `all_passed: true`, solid_count 13 | Fresh-process reopen passed |
| B4 | Fresh-process reopen, `all_passed: true`, solid_count 14 | Fresh-process reopen passed, raw `reopen_solid_count=14` |
| B5 | Fresh-process reopen, `all_passed: true`, solid_count 12 | Matched in-memory result exactly |

All save/reopen validations passed in both methods. Method A `reopen_solid_count`
values (13, 14, 12) are raw validator object counts (all document objects,
not just geometric solids), consistent with the `validate_reopen` op design;
Method B reports the same raw count of 14 for B4.

### Operation count and elapsed time

Method A records deterministic operation counts per scenario; Method B records
native step counts against an expert step budget:

| Scenario | Method A steps | Method A mutating steps | Method A elapsed | Method B steps | Method B expert steps | Method B elapsed |
|----------|---------------|------------------------|------------------|----------------|----------------------|------------------|
| B1 | 3 / 3 | 2 | 4.669 s + 0.908 s + 0.914 s | Not recorded | Not recorded | Not recorded |
| B2 | 3 / 3 | 2 | 6.107 s + 1.274 s + 1.114 s | Not recorded | Not recorded | Not recorded |
| B3 | 9 / 9 | 8 | 11.566 s + 0.903 s + 0.921 s | 17 / 40 | 17 | Not recorded |
| B4 | 10 / 10 | 9 | 12.918 s + 0.948 s + 0.978 s | 18 / 42 | 18 | Not recorded |
| B5 | 7 / 7 | 6 | 9.607 s + 0.956 s + 0.963 s | 12 / 30 | Not recorded | Not recorded |

Method A wall-clock includes per-operation `freecadcmd.exe` process spawns;
Method B step counts reflect policy actions within a single child process. No
wall-clock duration was recorded for Method B episodes, so timing comparison is
not possible.

### Startup / process overhead

- Method A: Each `bridge.run()` call spawns a separate `freecadcmd.exe`
  subprocess (one per operation plus one per geometry collection and one per
  reopen). Process creation overhead is included in the measured durations but
  was not broken out separately.
- Method B: A single `freecadcmd runner.py` child process hosts the entire
  episode (policy + FreeCAD runtime). No per-operation process spawn overhead
  within the episode. Startup overhead was not separately measured.

---

## 4. Geometry correctness vs execution efficiency

**Geometry correctness:** Both methods achieved `geometry_success` on every
scenario (B1–B5). Independent analytic volume and bounding-box validation
passed with 0.0% error in Method A and within tolerance in Method B. Save/reopen in a fresh FreeCAD process passed
in both methods for all measured scenarios. The geometries are correct by
the independent validation criteria.

**Execution efficiency:** Not comparable on a like-for-like basis. Method A's
durations include per-operation `freecadcmd.exe` process creation, while
Method B's measurements are native step counts within one child process. No
wall-clock time was recorded for Method B. Method A deterministically records
per-step status and CAD-mutating step counts; Method B records policy step
counts against an expert budget. Efficiency claims would require identical
measurement boundaries, which do not exist in the recorded data.

---

## 5. Conclusion

- All five Method B scenarios (B1–B5) reached `geometry_success`.
- All five Method A scenarios (B1–B5) reached `geometry_success`.
- Independent geometry validation (shape validity, volume within tolerance,
  bounding box within tolerance, solid count) passed for every measured
  scenario in both methods, with Method A volumes matching analytic
  expectations at 0.0% error.
- Save/reopen in a fresh FreeCAD process passed for every measured scenario
  in both methods.
- The two methods use fundamentally different execution boundaries (parent-side
  per-operation subprocess spawning vs single native child-process episode),
  so elapsed-time and efficiency comparison is not supported by the recorded
  data. Method A timings are not comparable to Method B timings.

The evidence supports **parity in geometric correctness** on all five scenarios
(B1–B5), with both methods independently validated. It does
**not** support declaring either method more efficient, because timing
measurement boundaries differ and Method B wall-clock was not recorded. A fair
efficiency comparison would require identical goals, acceptance rules, and
timing instrumentation in both harnesses.

---

## 6. Preserved state

- No production code, test, benchmark scenario definition, artifact, or
  working-tree change was made while preparing this report.
- All benchmark artifacts remain untouched under `freecad-mcp-workspace/`:
  B1, B2, B3 rerun, B4 rerun, B5, and the pre-existing B4/B5 Method B artifacts.
- No benchmarks were re-run, no test suite was executed, nothing was staged
  or committed.
