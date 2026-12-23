# Taiga-S1 integration

This document describes the current Taiga-S1 integration in FreeCAD_MCP: what
tools exist, how they behave, which environment variables they need, and where
the external Taiga-S1 runtime boundary lies.

## Overview

Taiga-S1 is an external, optional integration. FreeCAD_MCP does **not** host,
bundle, install, or implement the Taiga-S1 runtime. The Taiga-S1 package
(`freecad_s1`), PyTorch, model weights, and a separate Python interpreter must
be obtained and installed locally by the user. FreeCAD_MCP only invokes them
through isolated child processes, never importing FreeCAD, Torch, or Taiga in
the MCP server process.

Five MCP tools are registered:

| Tool | Local model required? | What it does |
| --- | --- | --- |
| `taiga_status` | No | Reports whether the isolated Taiga runtime is importable, plus interpreter, Python/Torch versions, and local-model directory state. Never loads weights or touches the network. |
| `taiga_score_actions` | Yes | Scores a non-empty list of candidate FreeCAD action ids for a supplied state and goal using `freecad_s1.Policy.score`. Returns calibrated probabilities. Never executes any action and never fabricates a plan. |
| `taiga_build` | No | Builds a Taiga-S1 goal in an isolated FreeCAD child process using the verified Expert-driven execution pipeline (feasibility, execution, atomic save, metadata, post-save validation). Requires `FREECAD_MCP_FREECAD_EXECUTABLE` and `FREECAD_MCP_TAIGA_SOURCE`. |
| `taiga_episode` | Yes | Runs one native Taiga-S1 closed-loop episode (Policy → Action → Executor) through the pinned native runtime. Requires `FREECAD_MCP_FREECAD_EXECUTABLE`, `FREECAD_MCP_TAIGA_SOURCE`, `FREECAD_MCP_TAIGA_PYTHON`, and `FREECAD_MCP_TAIGA_MODEL`. |
| `taiga_benchmark` | Yes | Runs one native Taiga-S1 benchmark scenario: episode + independent geometry validation (volume/bbox) + save/reopen verification in a fresh FreeCAD process. Same configuration as `taiga_episode`. |

The standard FreeCAD MCP tools work without Taiga-S1. Taiga is optional and its
absence must not affect Method A (direct agent-to-MCP operation) workflows.

## Upstream sources

| Item | Verified value |
| ---- | -------------- |
| Repository | <https://github.com/shhivv/taiga-s1> (redirects to `shhivv/biome-s1`) |
| Pinned revision | [`84fdd19c487658a59805531fa306fa40e8f72555`](https://github.com/shhivv/biome-s1/commit/84fdd19c487658a59805531fa306fa40e8f72555) (2026-10-08) |
| License | MIT, Copyright (c) 2026 Shiv Shanmugam |
| Distribution | `taiga-s1` |
| Python package | `freecad_s1` |
| Python requirement | `>=3.11` |
| Runtime dependencies | `torch>=2.3`, `numpy`, `safetensors`, `huggingface_hub` |
| Published weights | <https://huggingface.co/shhivv/taiga-s1> |

The upstream project was renamed to **Biome-S1** when it became a model family
(Taiga-S1 plus Mesa-S1). The `taiga-s1` repository URL still resolves, but the
canonical repository is now `shhivv/biome-s1`. This document pins the revision
above so the findings do not silently drift.

## What Taiga-S1 is

Taiga-S1 is a small (about 1.2M parameters) next-action model for FreeCAD
PartDesign workflows. A planner supplies an ordered goal of features (for
example a plate, a hole, a pattern, a fillet). Taiga-S1 reads a structured
snapshot of the live FreeCAD session and scores the commands that are valid at
that moment. It chooses *which command* to run; numeric values come from the
goal through a separate parameter stage.

The verified Python API is:

```python
from freecad_s1.model.net import from_pretrained
from freecad_s1.rollout import Policy

model = from_pretrained("path/to/local/taiga-s1")
policy = Policy(model, device="cpu")
probabilities = policy.score(state, goal, actions)
```

`state` and `goal` are records from `freecad_s1.schema` (`State.from_json` and
`Goal.from_json` accept JSON-compatible dictionaries). `actions` is a list of
command ids such as `PartDesign_Pad`, `Sketcher_CreateCircle`, `Select:Face+Z`,
or `Done`. `Policy.score` returns a mapping of action id to calibrated
probability, highest first.

Crucially, this API scores **one step**. It does not return a multi-step plan.
Producing a plan requires applying the chosen command to FreeCAD, reading the
new state, and repeating.

## Upstream runtime versus this integration

Upstream Taiga-S1 ships a larger runtime:

- it locates a FreeCAD Python interpreter through `FREECAD_PYTHON` and
  `FREECAD_LIB`;
- it starts a FreeCAD worker process (`python -m freecad_s1.runtime.worker`) and
  exchanges line-delimited JSON over stdin/stdout, prefixed with `@@S1 `;
- it snapshots the live document tree, selection, sketch state, and shape;
- it enumerates the currently valid actions;
- it executes commands and fills their task dialogs from the goal;
- for GUI demos, it also uses a local socket server inside FreeCAD.

This project does **not** adopt that runtime. Instead it uses only the verified
library API above, executed in a single isolated child process per request. The
FreeCAD bridge and Taiga runtime remain separate; neither is a persistent
service and neither uses sockets.

## Implemented architecture

```
MCP tool (taiga_status / taiga_score_actions)
  -> TaigaBackend (integrations/taiga/adapter.py)
  -> TaigaRuntime (integrations/taiga/runtime.py)
       |  writes request.json, sets FREECAD_MCP_TAIGA_REQUEST / _RESPONSE
       v
  configured Taiga Python + integrations/taiga/runner.py
       |  lazily imports freecad_s1 and torch, writes response.json
       v
  TaigaRuntime -> validated result -> typed MCP result
```

```
MCP tool (taiga_build)
  -> TaigaBuildBackend (app/taiga.py)
  -> BuildRuntime (integrations/taiga/build.py)
       -> TaigaChildRunner (integrations/taiga/child.py)
            -> FreeCAD child (freecadcmd) with freecad_s1 importable
                 |  Expert-driven build: feasibility + execution + save + validate
```

```
MCP tool (taiga_episode / taiga_benchmark)
  -> EpisodeRuntime (integrations/taiga/episode.py)
  -> TaigaRuntime (integrations/taiga/runtime.py)
       -> configured Taiga Python + integrations/taiga/runner.py
            -> freecad_s1 Policy + native Worker/HeadlessSession
                 |  Policy → Action → Executor closed-loop episode
```

Key properties:

- **One request / one response per invocation.** Temporary files carry both
  envelopes; there are no sockets, HTTP servers, or persistent workers.
- **Explicit interpreter only.** The parent process never falls back to
  `sys.executable`, the project interpreter, or FreeCAD's Python.
- **Parent import isolation.** Importing the MCP server, its tools, or
  `integrations.taiga` never imports `freecad_s1` or `torch`. Those imports live
  only inside `runner.py`, which executes in the child.
- **Strict local-only models.** Before `from_pretrained`, the runner requires a
  directory containing `config.json` (with a `config` object) and
  `model.safetensors`. A Hugging Face repository id is rejected; nothing is
  downloaded.
- **Bounded.** Each operation has a timeout (default 120 s,
  `FREECAD_MCP_TAIGA_TIMEOUT_SECONDS`; build `FREECAD_MCP_TAIGA_BUILD_TIMEOUT_SECONDS`
  default 120 s; episode `FREECAD_MCP_TAIGA_EPISODE_TIMEOUT_SECONDS` default 300 s);
  the child is killed on expiry.
- **Structured results.** Timeouts, crashes, malformed responses, structured
  child errors, and invalid input all map to `UnavailableReason` values instead
  of raw tracebacks.
- **Scores only.** `taiga_score_actions` ranks supplied candidate actions. It
  never executes a command and never fabricates a plan.

### `integrations/base.py`

- `IntegrationStatus` — available/unavailable state, optional version, and a
  structured `UnavailableReason`.
- `PlanStep` — an explicit, declarative operation plus parameters. It is data,
  not an executed command.
- `PlanningResult` — either a generated, non-empty plan or a structured
  unavailable result; an empty "successful" plan is rejected.
- `PlanningBackend` — a small abstract contract with `status()` and `plan()`.

`UnavailableReason` includes `NOT_INSTALLED`, `MISSING_DEPENDENCY`,
`INCOMPATIBLE`, `INVALID_REQUEST`, `RUNTIME_CONTEXT_REQUIRED`, plus `TIMEOUT`
and `RUNTIME_ERROR`.

The module imports only the standard library. It never imports FreeCAD, Torch,
or Taiga.

### `integrations/taiga/runner.py`

Standalone child script with two operations:

- `status` — checks importability of `freecad_s1`, the verified API modules, and
  `torch`/`safetensors`; reports distribution and Python versions; validates a
  configured local model **without loading weights**.
- `score_actions` — validates state, goal, actions, model directory, and device,
  then calls `from_pretrained`, `Policy(model, device=...)`, and
  `Policy.score(state, goal, actions)`. The returned mapping must contain
  exactly the requested actions with finite probabilities in `[0, 1]`.

The runner writes one JSON envelope to a file and sends diagnostics only to
stderr. Its error types are `NotInstalled`, `MissingDependency`, `Incompatible`,
`InvalidRequest`, and `RuntimeError`.

### `integrations/taiga/runtime.py`

Parent-side client. It validates the explicit interpreter and runner paths,
serializes one request, executes `subprocess.run([...])` with the configured
timeout, reads the response, and decodes the envelope. It raises typed errors
for missing configuration, missing files, timeouts, non-zero exits, missing or
invalid responses, malformed envelopes, and structured child failures. Helper
functions map those errors to `UnavailableReason`.

### `integrations/taiga/adapter.py`

`TaigaBackend` preserves the M5 public contract:

1. **`status()` / `status_report()`** — use the isolated runtime. The report adds
   the configured interpreter, Python/Torch versions, and local-model validation
   state. Status never loads weights.
2. **`score_actions(...)`** — validates input in the parent, then delegates to
   the child. Returns typed `ActionScore` values or a structured unavailable
   result. It does **not** execute any command.
3. **`plan(...)`** — returns `UnavailableReason.RUNTIME_CONTEXT_REQUIRED` when
   the runtime is available. It never fabricates a plan or claims that one was
   generated.

### `integrations/taiga/build.py`

Parent-side Build Runtime contract for `taiga_build`. Validates the goal,
orchestrates an injected child runner (`TaigaChildRunner`), and maps the child
response to a structured `BuildResult` (`ok`, `status`, `result`, `error`,
`error_type`). The child performs Expert-driven feasibility, execution, atomic
save, metadata writing, and in-child post-save validation.

### `integrations/taiga/child.py`

`TaigaChildRunner` launches an isolated FreeCAD console child (`freecadcmd`)
with `FREECAD_MCP_TAIGA_SOURCE` on `PYTHONPATH` so `freecad_s1` is importable.
It writes a request payload, runs the child, reads the response, and tears down
the process tree on completion or timeout.

### `integrations/taiga/episode.py`

`EpisodeRuntime` wraps `TaigaRuntime.run` to execute one native Taiga-S1
closed-loop episode. It passes `freecad_executable`, `taiga_source`,
`taiga_model`, `device`, and optional `save_path` to the child. The native step
budget is authoritative; the child runs Policy → Action → Executor through
`freecad_s1` `Worker`/`HeadlessSession` and returns a structured `EpisodeResult`.

### `integrations/taiga/benchmark.py`

`run_benchmark_scenario` orchestrates one `taiga_benchmark` scenario:

1. Resolve an isolated artifact path inside the workspace.
2. Run the native episode via `taiga_episode` with `save_path` set.
3. Independently validate the final-state geometry against expected
   volume/bounding-box values.
4. If the artifact was written, run `validate_reopen` in a fresh FreeCAD process
   via the existing bridge.
5. Classify the result: `geometry_success`, `geometry_quality_failure`,
   `model_failure`, `runtime_failure`, `invalid_goal`, or `save_reopen_failure`.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `FREECAD_MCP_TAIGA_PYTHON` | unset | Explicit Python interpreter containing `freecad_s1` and its dependencies. Required for `taiga_score_actions`, `taiga_episode`, `taiga_benchmark`. No fallback. |
| `FREECAD_MCP_TAIGA_SOURCE` | unset | Directory that makes `freecad_s1` importable (source checkout or installed package directory). Required for `taiga_build`, `taiga_episode`, `taiga_benchmark`. No fallback. |
| `FREECAD_MCP_TAIGA_MODEL` | unset | Local model directory containing `config.json` and `model.safetensors`. Required for scoring (`taiga_score_actions`, `taiga_episode`, `taiga_benchmark`). No fallback. |
| `FREECAD_MCP_TAIGA_DEVICE` | `cpu` | Device string passed to Taiga's model loader. |
| `FREECAD_MCP_TAIGA_TIMEOUT_SECONDS` | `120` | Per-operation timeout for `taiga_status`/`taiga_score_actions`. Must be positive. |
| `FREECAD_MCP_TAIGA_BUILD_TIMEOUT_SECONDS` | `120` | Per-build timeout for `taiga_build`. Must be positive. |
| `FREECAD_MCP_TAIGA_EPISODE_TIMEOUT_SECONDS` | `300` | Per-episode timeout for `taiga_episode`/`taiga_benchmark`. Must be positive. |

Taiga and Torch are **not** project dependencies, and `uv sync` does not install
them. Set `FREECAD_MCP_TAIGA_PYTHON` to a separate environment where they are
installed. Model weights must be obtained separately and pointed at with a
local directory; this project never downloads them.

## MCP tools

### `taiga_status`

Reports runtime availability, installed versions, configured interpreter/model,
and local-model validation. It never loads weights or touches the network. When
Taiga is absent it returns `available=false` with an actionable reason.

### `taiga_score_actions`

Accepts JSON `state`, JSON `goal`, and a non-empty list of distinct action ids,
then returns validated action/probability pairs. It requires a configured local
model and never executes any action.

### `taiga_build`

Builds a Taiga-S1 goal in an isolated FreeCAD child process using the verified
Expert-driven execution pipeline. Runs feasibility, execution, atomic save,
metadata, and in-child post-save validation. Requires
`FREECAD_MCP_FREECAD_EXECUTABLE` and `FREECAD_MCP_TAIGA_SOURCE`. Never imports
FreeCAD or Torch in the server process. PyTorch, Policy, model weights, and
scoring are not used.

### `taiga_episode`

Runs one native Taiga-S1 closed-loop episode (Policy → Action → Executor)
through the pinned native runtime. Requires
`FREECAD_MCP_FREECAD_EXECUTABLE`, `FREECAD_MCP_TAIGA_SOURCE`,
`FREECAD_MCP_TAIGA_PYTHON`, and `FREECAD_MCP_TAIGA_MODEL` (local directory).
Loads the model offline; nothing is downloaded. Never imports FreeCAD or Torch
in the server process.

### `taiga_benchmark`

Runs one native Taiga-S1 closed-loop episode as a benchmark scenario with
independent geometry validation and save/reopen verification. Saves the artifact
to an isolated per-run path inside the workspace, validates the final-state
geometry against analytically-expected volume/bounding-box values, then reopens
the saved artifact in a fresh FreeCAD process via the existing `validate_reopen`
mechanism. Returns a structured result with a classification separating
model/runtime failures from geometry-quality failures. Requires the same Taiga
configuration as `taiga_episode`. Never imports FreeCAD or Torch in the server
process.

## General interactive Method B: not implemented

The following remain **not implemented**:

- Taiga's worker/RPC client or GUI socket server;
- live FreeCAD state capture in a form Taiga accepts;
- enumerating valid actions from the bridge;
- applying model-produced commands and recomputing;
- general interactive state/action/execution-loop end-to-end tests and a fair
  Method A/Method B comparison;
- converting scores into a fabricated multi-step plan.

The implemented `taiga_build` is a separate, isolated Expert-driven goal build:
its child performs feasibility and execution, atomically saves an FCStd artifact,
writes metadata, and reopens/validates the saved artifact. This proves that
specific build path, not general interactive live-state control or a fair Method
A/B comparison.

## Guarded iterative skeleton (`integrations/taiga/workflow.py`)

`run_iterative_modeling` scores actions through `TaigaBackend`, selects the
highest-probability action, and terminates on `Done` before anything is
executed. It is a **guarded skeleton**, not a working Method B pipeline:

- not registered as an MCP tool, so no client can reach it;
- live state comes only from a caller-supplied `state_provider`; without one
  the run returns `runtime_context_required` instead of inventing a state;
- execution comes only from a caller-supplied `executor`; without one the
  selected action is reported and not executed;
- no Taiga action id is translated into a FreeCAD operation (in particular,
  `PartDesign_Pad` is *not* treated as `create_box`);
- fresh state is captured after each successful operation through the same
  provider;
- `success` is `True` only when Taiga selects `Done`; hitting
  `max_iterations` is reported as not-success.

It has never been run against real Taiga-S1 weights or FreeCAD. Its tests use
injected fakes and prove loop mechanics only.

## Direct and Hybrid workflows

The threaded-fastener rebuild test (`tests/test_threaded_fastener.py`) verifies
two workflows end-to-end through real MCP tools:

- **Direct (Method A):** Build all parts using `run_workflow` with allowlisted
  operations (`create_sketch`, `sketch_add_regular_polygon`, `sketch_pad`,
  `create_cylinder`, `boolean_cut`, `boolean_fuse`, `tubular_coil`,
  `freecad_sweep_wire`, `set_placement`). No Taiga involved.
- **Hybrid:** Build each part (Head, Shaft, DrilledNut) with `taiga_build`,
  copy the resulting solid into the main document with `copy_shape`, then run
  the Method A `finish` steps (fuse, tube/thread, cut, place).

Both workflows conclude with:

- Volume checks against analytically expected values (`inspect_object`).
- Shape validity and single-solid checks (`shape_diagnostics`).
- Save/reopen validation (`validate_reopen`).
- Collision-free sampled-pose checks: the Nut is placed at motion angles
  0/90/180/270/360 degrees around the bolt axis; `shape_to_shape` reports
  `intersection_volume_mm3` between Bolt and Nut at each pose, and assembly is
  accepted only when every interference value is at or below tolerance.
- A rejected-operation check: an out-of-range boolean cut returns
  `geometry_failures == 1` and `BOOLEAN_NO_EFFECT`, with no orphaned object
  left in the document.

This establishes collision-free sampled-pose assembly acceptance only. It does
**not** establish actual thread engagement, mechanical load-bearing, or any
engineering-certified fastener validation.

## Verification in this repository

The default test suite needs no Taiga, Torch, model weights, or network:

- `tests/test_taiga_runner.py` executes the real runner against a fake
  `freecad_s1` package, covering status, local model validation, successful
  scoring, malformed upstream results, and missing dependencies.
- `tests/test_taiga_runtime.py` uses fake runner scripts to cover timeouts,
  non-zero exits, missing responses, invalid JSON, malformed envelopes, and
  structured child errors.
- `tests/test_taiga_adapter.py` covers the public contract, score validation,
  error mapping, `plan()` deferral, and fresh-interpreter import isolation with
  `torch` and `freecad_s1` blocked.
- `tests/test_taiga_workflow.py` covers the M7 loop with an injected runtime,
  state provider, and executor: `Done` termination without execution, fresh
  state capture, partial/malformed score envelopes, timeout mapping, and
  iteration caps. It does not exercise real Taiga or FreeCAD.
- `tests/test_taiga_build.py` and `tests/test_taiga_build_tool.py` cover the
  `taiga_build` path.
- `tests/test_taiga_episode.py` covers the `taiga_episode` path.
- `tests/test_taiga_benchmark.py` covers the `taiga_benchmark` path.
- `tests/test_server.py` checks tool registration and structured
  unavailable behaviour.
- `tests/test_config.py` covers the Taiga settings and invalid values.
- `tests/test_threaded_fastener.py` covers Direct and Hybrid threaded-fastener
  rebuilds through real MCP tools (requires FreeCAD console executable;
  hybrid also requires `FREECAD_MCP_TAIGA_SOURCE`).

`tests/test_taiga_integration.py` is an **optional real-runtime** test. It skips
unless all of the following hold:

- `FREECAD_MCP_TAIGA_PYTHON` points at an existing interpreter;
- `FREECAD_MCP_TAIGA_MODEL` points at an existing local model directory;
- for the scoring test only, `FREECAD_MCP_TAIGA_TEST_STATE`,
  `FREECAD_MCP_TAIGA_TEST_GOAL`, and `FREECAD_MCP_TAIGA_TEST_ACTIONS` provide
  schema-valid JSON.

It never downloads or installs anything. No test claims real compatibility
unless that opt-in test actually runs and passes.
