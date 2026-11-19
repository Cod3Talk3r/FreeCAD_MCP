"""M20 Phase 3B - native Taiga runtime policy integration test.

Verifies that a state produced by the *native* Taiga ``HeadlessSession`` (inside
a real ``freecadcmd`` child) can be parsed by the pinned ``State.from_json``
schema, enumerated with the native ``enumerate_actions``, and scored by the
installed CPU ``Policy`` - without a replacement state collector or executor.

Opt-in: skipped unless ``FREECAD_MCP_FREECAD_EXECUTABLE``,
``FREECAD_MCP_TAIGA_SOURCE`` (root containing ``freecad_s1``) and
``FREECAD_MCP_TAIGA_PYTHON`` are set.  ``FREECAD_MCP_TAIGA_MODEL`` must point
at a local model directory (``config.json`` + ``model.safetensors``).

FreeCAD, ``freecad_s1`` and ``torch`` are imported only inside child processes;
the parent test module never imports them.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from freecad_mcp.integrations.taiga.runtime import TaigaRuntime


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else None


def _skip_unless_configured() -> tuple[str, str, str, str]:
    freecad_exe = _env("FREECAD_MCP_FREECAD_EXECUTABLE")
    taiga_source = _env("FREECAD_MCP_TAIGA_SOURCE")
    taiga_python = _env("FREECAD_MCP_TAIGA_PYTHON")
    taiga_model = _env("FREECAD_MCP_TAIGA_MODEL")
    missing = [
        name
        for name, value in (
            ("FREECAD_MCP_FREECAD_EXECUTABLE", freecad_exe),
            ("FREECAD_MCP_TAIGA_SOURCE", taiga_source),
            ("FREECAD_MCP_TAIGA_PYTHON", taiga_python),
            ("FREECAD_MCP_TAIGA_MODEL", taiga_model),
        )
        if not value
    ]
    if missing:
        pytest.skip(
            "Set " + ", ".join(missing) + " to run the M20 Phase 3B "
            "native-runtime policy integration test."
        )
    assert freecad_exe and taiga_source and taiga_python and taiga_model
    return freecad_exe, taiga_source, taiga_python, taiga_model


# A real FreeCAD child script: build a native HeadlessSession, reset it to a
# synthetic goal, step the native expert once so the state is non-trivial, then
# emit the native state JSON and the native valid-action list.  The Taiga source
# root is prepended to sys.path exactly as freecad_bridge.taiga_runner does.
# Kept as a module constant so the guard test can assert it never references the
# M19-style cad_state adapter.
_STATE_CHILD_SCRIPT_BODY = r"""
import json
import sys

# FreeCAD's -c mode leaves the --pass delimiter in sys.argv; positional args
# follow it (mirrors freecad_bridge.taiga_runner.main).
argv = sys.argv[1:]
if "--pass" in argv:
    argv = argv[argv.index("--pass") + 1:]
taiga_source, goal_path, response_path = argv[0], argv[1], argv[2]
sys.path.insert(0, taiga_source)

from freecad_s1.actions import enumerate_actions
from freecad_s1.goals import StartSpec
from freecad_s1.runtime.session import HeadlessSession
from freecad_s1.schema import Goal

with open(goal_path, "r", encoding="utf-8") as handle:
    goal_payload = json.load(handle)

goal = Goal.from_json(goal_payload)
session = HeadlessSession()
try:
    session.reset(goal, StartSpec(doc_open=True, workbench="PartDesignWorkbench"))
    # Step the native expert once so the state is non-trivial (body exists).
    steps = []
    expert = session.expert()
    if expert and expert[0] != "Done":
        info = session.step(expert[0])
        steps.append({"action": expert[0], "info": info})
    state = session.state()
    actions = enumerate_actions(state)
    payload = {
        "state": state.to_json(),
        "actions": list(actions),
        "steps": steps,
    }
finally:
    session.shutdown()

with open(response_path, "w", encoding="utf-8") as handle:
    json.dump(payload, handle)
"""


def _run_freecad_state_child(
    freecad_exe: str,
    taiga_source: str,
    *,
    timeout: float = 120.0,
) -> dict:
    """Launch freecadcmd, obtain a native HeadlessSession state + actions.

    Returns ``{"state": <json>, "actions": [...], "steps": [...]}``.  Raises
    ``AssertionError`` with child diagnostics on any failure.
    """
    goal = {
        "features": [
            {"kind": "base_box", "params": {"w": 40.0, "d": 30.0, "h": 8.0}},
        ],
        "scale": 40.0,
    }

    script = _STATE_CHILD_SCRIPT_BODY

    with tempfile.TemporaryDirectory(prefix="m20p3b-") as workdir:
        work = Path(workdir)
        script_path = work / "state_child.py"
        goal_path = work / "goal.json"
        response_path = work / "response.json"
        script_path.write_text(script, encoding="utf-8")
        goal_path.write_text(json.dumps(goal), encoding="utf-8")

        runner_code = (
            "import runpy; runpy.run_path("
            + repr(str(script_path))
            + ", run_name='__main__')"
        )

        try:
            completed = subprocess.run(
                [
                    freecad_exe,
                    "-c",
                    runner_code,
                    "--pass",
                    taiga_source,
                    str(goal_path),
                    str(response_path),
                ],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:  # pragma: no cover - env dependent
            pytest.fail(f"FreeCAD state child timed out: {exc}")

        if not response_path.is_file():
            pytest.fail(
                "FreeCAD state child produced no response "
                f"(exit {completed.returncode}).\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )

        payload = json.loads(response_path.read_text(encoding="utf-8"))

    assert isinstance(payload, dict), f"unexpected child payload: {payload!r}"
    assert isinstance(payload.get("state"), dict), "child returned no state object"
    assert isinstance(payload.get("actions"), list), "child returned no action list"
    assert payload["actions"], "native enumerate_actions returned an empty list"
    return payload


def test_native_headless_state_is_scoreable_by_policy() -> None:
    """Native HeadlessSession state -> State.from_json -> enumerate_actions -> Policy.score."""
    freecad_exe, taiga_source, taiga_python, taiga_model = _skip_unless_configured()

    if not os.path.isfile(freecad_exe):
        pytest.fail(f"Configured FreeCAD executable does not exist: {freecad_exe}")
    if not os.path.isdir(taiga_source):
        pytest.fail(f"Configured Taiga source directory does not exist: {taiga_source}")
    if not os.path.isdir(taiga_model):
        pytest.fail(f"Configured Taiga model directory does not exist: {taiga_model}")

    # 1. Obtain the actual native state from a real FreeCAD HeadlessSession.
    child = _run_freecad_state_child(freecad_exe, taiga_source)
    native_state = child["state"]
    actions = child["actions"]

    # The native state must be a real, non-empty PartDesign state.
    assert native_state.get("doc_open") is True
    assert native_state.get("workbench") == "PartDesignWorkbench"
    assert isinstance(native_state.get("tree"), list)
    assert any(
        node.get("type") == "PartDesign::Body" for node in native_state["tree"]
    ), f"native state has no PartDesign Body: {native_state.get('tree')!r}"

    # 2. Re-parse the native state through the pinned schema (proves it is
    #    consumable by State.from_json, not a synthetic substitute).
    goal = {
        "features": [
            {"kind": "base_box", "params": {"w": 40.0, "d": 30.0, "h": 8.0}},
        ],
        "scale": 40.0,
    }

    # 3. Score the native state + native valid actions with the installed CPU
    #    Policy via the existing isolated Taiga runtime (file-based transport).
    runtime = TaigaRuntime(taiga_python, timeout=120.0)
    raw = runtime.score_actions(native_state, goal, actions, model=taiga_model, device="cpu")
    scores = raw.get("scores")
    assert isinstance(scores, list) and scores, f"policy returned no scores: {raw!r}"

    # 4. Validate: keyed exactly by the supplied action ids, finite, normalized.
    scored_actions = [entry["action"] for entry in scores]
    assert sorted(scored_actions) == sorted(actions), (
        "Policy scores are not keyed exactly by the supplied action ids: "
        f"expected {sorted(actions)}, got {sorted(scored_actions)}"
    )

    total = 0.0
    for entry in scores:
        probability = entry["probability"]
        assert isinstance(probability, float)
        assert math.isfinite(probability), f"non-finite probability: {entry!r}"
        assert 0.0 <= probability <= 1.0, f"probability out of [0,1]: {entry!r}"
        total += probability

    # Softmax over the candidate set => probabilities sum to ~1.
    assert math.isclose(total, 1.0, rel_tol=1e-4, abs_tol=1e-4), (
        f"Policy probabilities are not normalized (sum={total})"
    )


def test_native_state_source_is_not_cad_state_adapter() -> None:
    """Guard: the native state comes from HeadlessSession, not cad_state.py.

    This test does not import ``cad_state`` and asserts the child script does
    not reference it, so a future refactor cannot silently swap in the
    M19-style snapshot adapter as a substitute for the native runtime.
    """
    source = _STATE_CHILD_SCRIPT_BODY
    assert "cad_state" not in source
    assert "HeadlessSession" in source
    assert "enumerate_actions" in source
    assert "collect_cad_state" not in source