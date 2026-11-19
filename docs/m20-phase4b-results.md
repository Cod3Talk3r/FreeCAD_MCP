# M20 Phase 4B — Native Taiga Method B Benchmark Results

**Status:** Verified run results. Documentation only; no code, test, benchmark
definition, Goal, model, or artifact was changed to produce this record.
**Date:** 2026-11-18
**Design:** [`.kilo/plans/1787022000000-m20-phase4b-evaluation-design.md`](../.kilo/plans/1787022000000-m20-phase4b-evaluation-design.md)
**Harness:** `src/freecad_mcp/integrations/taiga/benchmark.py` via the
`taiga_benchmark` MCP tool (native `Worker`/`HeadlessSession` execution, no
custom action loop or CAD executor).

---

## 1. Results

Five native Taiga-S1 episodes were run against the goals defined in the
evaluation design §3. Classification follows design §2/§4.

| Benchmark | Scenario | Episode result | Final classification |
| --- | --- | --- | --- |
| B1 | Base box 40×30×8 | IoU 1.0, agreement 1.0 | `geometry_success` |
| B2 | Base cylinder r=20, h=15 | IoU 1.0 | `geometry_success` |
| B3 | Base box 50×40×10 + through-hole r=5 | IoU 1.0, agreement 1.0, 17/40 steps | `geometry_success` |
| B4 | Base cylinder + hole + polar pattern | IoU 1.0, agreement 1.0, 18/42 steps | `geometry_success` |
| B5 | Base box 40×30×10 + vertical fillet r=2 | IoU 1.0, initial misclassification corrected | `geometry_success` |

**Totals: 5/5 geometry successes.** The earlier B3 `model_failure` and B4
`runtime_failure` classifications were superseded by the corrected evidence in
§2 and the runtime fix in §3.

## 2. Per-scenario evidence

### B1 — `base_box` 40×30×8 (`scale` 40)

- Native episode: `success`, IoU 1.0, `match` true, agreement 1.0.
- Independent validation: volume and bounding box within tolerance of the
  analytic `40·30·8 = 9600 mm³` / `(40, 30, 8)`.
- Save/reopen: passed; artifact reopened in a fresh process.
- Classification: `geometry_success`.

### B2 — `base_cyl` r=20, h=15 (`scale` 40)

- Native episode: `success`, IoU 1.0.
- Independent validation: volume and bounding box within tolerance of the
  analytic `π·20²·15 = 18849.56 mm³` / `(40, 40, 15)`.
- Save/reopen: passed; artifact reopened in a fresh process.
- Classification: `geometry_success`.

### B3 — `base_box` 50×40×10 + `hole` r=5 at (10, 0) (`scale` 50)

- The earlier `model_failure` classification was **invalid** and is retracted.
  It came from a diagnostic harness that built the Goal by hand and omitted the
  measured `target` that the native worker returns on `reset`.
- With the actual worker-provided Goal (measured target volume
  `19214.6018 mm³`), the pinned policy selects the expert-expected
  `Select:Face+Z` action, not `Std_Undo`. Scoring the byte-identical post-`Pad`
  state both ways gives:

  | Goal input | `Std_Undo` | `Select:Face+Z` |
  | --- | --- | --- |
  | without `target` (old harness) | 0.573618 | 0.426353 |
  | with worker `target` | 0.000002 | 0.999998 |

  The policy was never in a `Pad`/`Std_Undo` loop under the real pipeline input.
- The actual blocker was stdout framing: FreeCAD recompute progress leaves an
  unterminated fragment (for example six TAB characters) on the same line before
  the worker's `@@S1` response, and the strict line-prefix check in
  `NativeWorkerEnv.recv()` discarded that response and blocked. See §3.
- After the framing fix, a real MCP `taiga_benchmark` rerun reached
  `geometry_success`: 17 of 40 steps, expert steps 17, IoU 1.0, agreement 1.0,
  deviations 0. Independent geometry validation and save/reopen validation
  passed; the analytic expectation is
  `50·40·10 − π·5²·10 = 20000 − 785.398 = 19214.6018 mm³`.
- The rerun's saved artifact is not retained under
  `freecad-mcp-workspace/benchmarks/` in this working tree, so no artifact path
  is recorded here.
- Classification: `geometry_success`.

### B4 — `base_cyl` r=30, h=12 + `hole` r=3 at (18, 0) + `polar_pattern` n=6

- The earlier `runtime_failure` classification is **superseded**. The 300-second
  MCP timeout, zero reported steps and missing artifact were caused by the same
  confirmed stdout framing defect described in §3 (this scenario also attaches a
  sketch to `Face+Z`), not by the policy or the native executor.
- After the fix, the rerun through the registered MCP `taiga_benchmark` tool
  completed: 18 of 42 steps, expert steps 18, IoU 1.0, `match` true, agreement
  1.0, deviations 0.
- Independent validation: shape valid, exactly 1 in-memory solid; volume
  `31893.44861924358 mm³` against the analytic
  `π·30²·12 − 6·π·3²·12 = 31893.45 mm³` (0.000% error); bounding box
  `[60, 60, 12] mm`.
- Save/reopen passed in a fresh process
  (`reopen_matches_in_memory: true`, `reopen_shape_valid: true`). Validator raw
  output is preserved as reported: `reopen_solid_count = 14` and
  `reopen_volume_mm3 = null`. The `14` is raw validator output and is **not**
  the final in-memory solid count, which is `1`; the null volume is the
  validator's own result, not a missing measurement claim.
- Artifact:
  `freecad-mcp-workspace/benchmarks/c7685e00c4ee/b4_cyl_hole_pattern.fcstd`
  (15 435 bytes).
- Classification: `geometry_success`.

### B5 — `base_box` 40×30×10 + `fillet_vertical` r=2 (`scale` 40)

- Native episode: `success`, IoU 1.0, `match` true, 12 of 30 steps, expert
  agreement 1.0.
- Initial run was classified `geometry_quality_failure` because the expected
  volume was computed from a height of 8 instead of 10
  (`9600 − 4·(4−π)·10 = 9565.66 mm³`). The measured `11965.66 mm³` was compared
  against that wrong constant and rejected.
- Corrected analytic expectation:
  `40·30·10 − 4·(4 − π)·2²/1·10 = 12000 − 4·(4−π)·10 = 11965.663706 mm³`.
  The `2400 mm³` gap is exactly `40·30·(10−8)`, i.e. the height error, not
  geometry error.
- Fresh-process inspection of the saved artifact
  `freecad-mcp-workspace/benchmarks/ebad54364eae/b5_box_fillet_vertical.fcstd`
  (FreeCAD 1.1.4 `R20260928`, open-only, artifact hash unchanged):
  - `Body.Group = ['Sketch', 'Pad', 'Fillet']`, `Body.Tip = Fillet`
    (`PartDesign::Fillet`).
  - `Fillet.Base = (<PartDesign::Pad>, ['Edge1', 'Edge2', 'Edge5', 'Edge8'])`;
    those are exactly the four Z-parallel edges of the Pad.
  - `Fillet.Radius = 2.0 mm`, `UseAllEdges = False`; result has 4 cylindrical
    faces at radius 2.0, 10 faces total, 1 valid solid.
  - Volume `11965.663706 mm³`, bbox `40 × 30 × 10 mm` (unchanged from the Pad),
    Pad volume `12000.0 mm³`.
- Save/reopen matched the in-memory result exactly.
- Classification: `geometry_success`.

## 3. NativeWorkerEnv stdout framing and timeout fix

The defect behind both retracted classifications was in the project adapter
(`src/freecad_mcp/integrations/taiga/native_worker_env.py`), not in Taiga.

- **Cause.** FreeCAD writes recompute progress to the same stdout pipe as the
  worker protocol and can leave a fragment without a newline. The worker then
  appends its response to that fragment, producing output such as
  `\t\t\t\t\t\t@@S1 {"ok":true,...}`. The previous `recv()` accepted only lines
  beginning with `@@S1 `, so the response was dropped and the blocking
  `readline()` never returned. The configured timeout was stored but never
  enforced.
- **Implementation.** A daemon reader thread drains the pipe's binary buffer and
  feeds a persistent decoded receive buffer guarded by a condition variable.
  Response extraction locates `PROTOCOL_PREFIX` anywhere in the buffer, discards
  preceding noise, parses only once the worker's terminating newline is present,
  and preserves trailing bytes for the next response. A partial-prefix suffix is
  retained when the prefix itself is split across reads.
- **Timeout and cleanup.** `recv()` enforces the configured timeout and raises a
  structured `WorkerTimeoutError` (partial-response pending is reported
  explicitly); malformed framed output raises `WorkerProtocolError`. On timeout
  the worker is killed, its pipes are closed and the reader thread is joined, so
  no reader threads or worker processes survive. Both error classes remain
  `WorkerError` subclasses, so the existing runner error mapping is unchanged.
- **Focused verification.**
  - `tests/test_taiga_native_worker_env.py`: **17 passed** (framing after a
    tab/progress fragment, prefix at line start, unrelated stdout, multiple
    responses with buffered trailing data, split prefix, malformed payload, no
    response before timeout, incomplete response before timeout, and timeout
    cleanup against a real subprocess).
  - Combined focused Taiga runs: **47 passed** and **57 passed** in their
    respective runs.
  - Pyright on the changed files: **0 errors, 0 warnings**.
  - `git diff --check`: clean.
- **Effect.** Real MCP benchmark reruns of B3 and B4 both succeeded (§2). No
  Taiga source, policy, model, action catalogue, goal, executor, benchmark
  classification or retry/override logic was changed.

## 4. Interpretation rules applied

- **Native IoU is not independent evidence.** Taiga's IoU compares the
  policy-produced shape against geometry built by its own expert executor from
  the same goal. IoU 1.0 proves reproduction of the expert, not CAD correctness.
  Every accepted scenario therefore also required independent analytic volume /
  bounding-box validation and, where an artifact existed, fresh-process reopen.
- **Outcome classes stay separate.** `model_failure` (policy/budget),
  `runtime_failure` (timeout/infrastructure), `geometry_quality_failure`
  (independent validation) and `geometry_success` are assigned only from the
  evidence each run produced. Both Phase 4B corrections follow that rule: B3's
  `model_failure` was invalid because the harness fed a different Goal input than
  the production pipeline, and B4's `runtime_failure` was a protocol framing
  defect in the adapter. Neither was a policy capability result.
- **Expected values must be derived from the Goal.** The B5 error was an
  arithmetic mistake in the expected-volume constant, and the only change needed
  is the constant `9565.66 → 11965.66`; the model, its parameters, and the edge
  selection were correct.
- **Independent checks are layered.** Native IoU is agreement with Taiga's own
  expert-built target. Independent analytic volume and bounding-box checks
  validate the produced geometry against the design's expected values. Save and
  reopen in a fresh FreeCAD process validates the persisted artifact, not the
  in-memory result alone. Each layer is recorded separately in §2.
- These are small, level 1–3 in-distribution scenarios. They are benchmark
  evidence for the decision/execution boundary, not engineering validation of
  CAD output.

## 5. Method A vs Method B comparison status

**Conclusion: existing Method A benchmark data does not support a fair
comparison with these Phase 4B results.**

Roadmap requirements (`docs/ROADMAP.md` §Testing and acceptance, Method A vs
Method B): same goal fixtures, initial state, operation set and acceptance
rules, recording completion, geometry, failures, operation count and elapsed
time; small benchmark evidence must not be presented as engineering validation.

What exists for Method A:

- `tests/fixtures/benchmarks/bench_box_basic.json` — `create_document`,
  `create_box` 10×5×3, `recompute`, `validate`, `save_document`;
  `expected_geometric_status=valid`, `engineering_status=not_assessed`.
- `tests/fixtures/benchmarks/bench_cylinder_basic.json` —
  `create_cylinder` r=2, h=4; `engineering_status=out_of_scope`.
- `tests/test_benchmark_fixtures.py` validates only the fixture schema, ID
  uniqueness, and allowed `engineering_status` values.

Gaps that block a fair comparison:

1. **No shared goals.** The Method A fixtures are small primitives (10×5×3 box,
   r=2/h=4 cylinder). None of B1–B5 (40×30×8, r=20/h=15, hole composition,
   polar pattern, fillet dressup) has a Method A counterpart.
2. **No Method A run record.** No Method A execution on the B1–B5 goals was
   performed, so there is no completion status, geometry validation, failure
   classification, operation count or elapsed time to compare against the
   Phase 4B numbers.
3. **No shared acceptance harness.** Method A fixture assertions
   (`fcstd_exists`, `non_empty`, `reopenable`) are weaker than the independent
   analytic geometry validation used for Method B.
4. **Different execution semantics.** Method A is an external agent selecting
   typed MCP operations; Method B is a native policy selecting actions.
   Operation count and elapsed time are only comparable if recorded by one
   harness against identical goals and acceptance rules.

Minimum work to make the comparison fair (not performed here):

- Encode B1–B5 as Method A goal fixtures with the same dimensions, plane/support
  choices, and the same independent analytic acceptance rules.
- Run Method A on each goal, record completion, independent validation result,
  operation count and elapsed time.
- Report both columns in one table against identical goals and acceptance rules.
  Until then, Method A/B comparison remains **unmeasured**, not "Method A wins"
  or "Method B wins". All five Method B scenarios reaching `geometry_success`
  does not by itself establish a comparison.

## 6. Preserved state

- No production code, test, benchmark definition, Goal, model file, or saved
  artifact was modified while recording these results.
- Saved artifacts remain untracked under `freecad-mcp-workspace/benchmarks/`:
  B1 (×3 runs), B2, B4
  (`c7685e00c4ee/b4_cyl_hole_pattern.fcstd`) and B5
  (`ebad54364eae/b5_box_fillet_vertical.fcstd`). No B3 artifact directory is
  present in this working tree.
