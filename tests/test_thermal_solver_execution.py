"""Focused tests for ``_thermal_execute_solver``.

Failure modes (nonzero exit, timeout, missing/empty FRD, missing executable,
artifact preservation, naming, containment) are exercised in the parent
interpreter by injecting a fake ``_run_solver_with_tree`` and a fake
``_fem_find_ccx`` -- no production-only hooks.  The success case runs the real
CalculiX 2.22 that ships beside the configured FreeCAD executable, inside the
FreeCAD child process (so ``_fem_find_ccx`` derives ccx from ``sys.executable``).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import freecad_mcp
from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import FreeCadBridge, find_freecad_executable

_DISCOVERED = find_freecad_executable()
_SRC = str(Path(freecad_mcp.__file__).parent.parent)

requires_freecad = pytest.mark.skipif(
    _DISCOVERED is None,
    reason="FreeCAD console executable not found (install FreeCAD or set FREECAD_MCP_FREECAD_EXECUTABLE).",
)

_MARKER = "THERMAL_SOLVER_OK"


def _settings() -> Settings:
    return Settings(freecad_executable=str(_DISCOVERED), freecad_timeout_seconds=120)


def _inject(monkeypatch, run_fn, ccx="ccx"):
    from freecad_mcp.freecad_bridge import runner

    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: ccx)
    monkeypatch.setattr(runner, "_run_solver_with_tree", run_fn)
    return runner


def _ok_run(contents="FRD"):
    def _run(cmd, cwd=None, timeout=None, **kwargs):
        stem = Path(cmd[1]).name
        (Path(cwd) / (stem + ".frd")).write_text(contents, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    return _run


def _side_files_run(rc=0):
    def _run(cmd, cwd=None, timeout=None, **kwargs):
        stem = Path(cmd[1]).name
        cwd = Path(cwd)
        for suffix in (".sta", ".cvg", ".12d", ".frd"):
            (cwd / (stem + suffix)).write_text("side", encoding="utf-8")
        (cwd / "spooles.out").write_text("side", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")

    return _run


# ---------------------------------------------------------------------------
# 3. Nonzero process exit.
# ---------------------------------------------------------------------------

def test_nonzero_exit_rejected(tmp_path, monkeypatch):
    def _run(cmd, cwd=None, timeout=None, **kwargs):
        return subprocess.CompletedProcess(cmd, 2, stdout="o" * 5000, stderr="e" * 5000)

    runner = _inject(monkeypatch, _run)
    res = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert res["ok"] is False
    assert res["error_code"] == "solver_failed"
    assert res["return_code"] == 2
    assert res["generation"] == 1
    assert len(res["stdout"]) <= 4000 and len(res["stderr"]) <= 4000
    assert Path(res["deck_path"]).is_file()


# ---------------------------------------------------------------------------
# 4. Timeout.
# ---------------------------------------------------------------------------

def test_timeout_rejected(tmp_path, monkeypatch):
    def _run(cmd, cwd=None, timeout=None, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout, output="o" * 5000, stderr="e" * 5000)

    runner = _inject(monkeypatch, _run)
    res = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert res["ok"] is False
    assert res["error_code"] == "solver_timeout"
    assert res["return_code"] is None
    assert len(res["stdout"]) <= 4000 and len(res["stderr"]) <= 4000
    assert Path(res["deck_path"]).is_file()


# ---------------------------------------------------------------------------
# 5. Missing executable.
# ---------------------------------------------------------------------------

def test_missing_executable_rejected(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _ok_run(), ccx=None)
    with pytest.raises(ValueError, match="calculix executable not found"):
        runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)


# ---------------------------------------------------------------------------
# 6. Missing FRD output.
# ---------------------------------------------------------------------------

def test_missing_frd_rejected(tmp_path, monkeypatch):
    def _run(cmd, cwd=None, timeout=None, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    runner = _inject(monkeypatch, _run)
    res = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert res["ok"] is False
    assert res["error_code"] == "missing_frd"


# ---------------------------------------------------------------------------
# 6b. CalculiX side files (.sta/.cvg/.12d/spooles.out) cleanup (M22 obs 3).
# ---------------------------------------------------------------------------

def test_side_files_cleaned_on_success(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _side_files_run(rc=0))
    res = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert res["ok"] is True, res
    stem = Path(res["deck_path"]).stem
    for suffix in (".sta", ".cvg", ".12d"):
        assert not (tmp_path / (stem + suffix)).exists(), suffix
    assert not (tmp_path / "spooles.out").exists()
    # Provenance artifacts preserved.
    assert Path(res["deck_path"]).is_file() and Path(res["frd_path"]).is_file()


def test_side_files_cleaned_on_failure(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _side_files_run(rc=2))
    res = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert res["ok"] is False
    stem = Path(res["deck_path"]).stem
    for suffix in (".sta", ".cvg", ".12d"):
        assert not (tmp_path / (stem + suffix)).exists(), suffix
    assert not (tmp_path / "spooles.out").exists()


# ---------------------------------------------------------------------------
# 7. Empty FRD output.
# ---------------------------------------------------------------------------

def test_empty_frd_rejected(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _ok_run(contents=""))
    res = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert res["ok"] is False
    assert res["error_code"] == "missing_frd"


# ---------------------------------------------------------------------------
# 10. Deterministic generation-specific naming.
# ---------------------------------------------------------------------------

def test_deterministic_generation_naming(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _ok_run())
    r1 = runner._thermal_execute_solver("deck", str(tmp_path), 1)
    assert Path(r1["deck_path"]).name == "deck.r1.inp"
    assert Path(r1["frd_path"]).name == "deck.r1.frd"
    assert Path(r1["dat_path"]).name == "deck.r1.dat" if r1.get("dat_path") else True
    r2 = runner._thermal_execute_solver("deck", str(tmp_path), 2)
    assert Path(r2["deck_path"]).name == "deck.r2.inp"
    assert Path(r2["frd_path"]).name == "deck.r2.frd"


# ---------------------------------------------------------------------------
# 11. Workspace path containment.
# ---------------------------------------------------------------------------

def test_workspace_path_containment(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _ok_run())
    res = runner._thermal_execute_solver("deck", str(tmp_path), 1)
    root = Path(tmp_path).resolve()
    for key in ("deck_path", "frd_path"):
        Path(res[key]).resolve().relative_to(root)
    if res.get("dat_path"):
        Path(res["dat_path"]).resolve().relative_to(root)


# ---------------------------------------------------------------------------
# 8. Existing successful artifact preserved after a failed attempt.
# ---------------------------------------------------------------------------

def test_failed_attempt_preserves_prior_success(tmp_path, monkeypatch):
    state = {"mode": "ok"}

    def _run(cmd, cwd=None, timeout=None, **kwargs):
        stem = Path(cmd[1]).name
        if state["mode"] == "ok":
            (Path(cwd) / (stem + ".frd")).write_text("GOOD", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 3, stdout="", stderr="")

    runner = _inject(monkeypatch, _run)
    r1 = runner._thermal_execute_solver("deck", str(tmp_path), 1)
    assert r1["ok"] is True
    frd1 = Path(r1["frd_path"])
    before = (frd1.read_bytes(), frd1.stat().st_mtime_ns)

    state["mode"] = "fail"
    r2 = runner._thermal_execute_solver("deck", str(tmp_path), 1)
    assert r2["ok"] is False
    # Prior successful result is byte- and mtime-identical (never overwritten).
    assert (frd1.read_bytes(), frd1.stat().st_mtime_ns) == before
    # The failed attempt used a distinct, collision-safe stem.
    assert Path(r2["deck_path"]).name == "deck.r1.a2.inp"
    assert Path(r2["deck_path"]) != Path(r1["deck_path"])


# ---------------------------------------------------------------------------
# 9. Repeated same-generation execution without overwriting the earlier result.
# ---------------------------------------------------------------------------

def test_repeated_same_generation_no_overwrite(tmp_path, monkeypatch):
    runner = _inject(monkeypatch, _ok_run())
    r1 = runner._thermal_execute_solver("deck", str(tmp_path), 1)
    frd1 = Path(r1["frd_path"])
    before = (frd1.read_bytes(), frd1.stat().st_mtime_ns)

    r2 = runner._thermal_execute_solver("deck", str(tmp_path), 1)
    assert r2["ok"] is True
    assert Path(r2["deck_path"]).name == "deck.r1.a2.inp"
    assert Path(r2["frd_path"]) != frd1
    # Earlier successful result untouched; both coexist.
    assert (frd1.read_bytes(), frd1.stat().st_mtime_ns) == before
    assert frd1.is_file() and Path(r2["frd_path"]).is_file()


# ---------------------------------------------------------------------------
# 1-2. Real CalculiX 2.22 success with an analytical steady-state deck.
# ---------------------------------------------------------------------------

_PRELUDE = (
    "import sys; sys.path.insert(0, {_src!r})\n"
    "import json\n"
    "from pathlib import Path\n"
    "from freecad_mcp.freecad_bridge.runner import (\n"
    "    _thermal_assemble_solve_input,\n"
    "    _thermal_execute_solver,\n"
    ")\n"
    "workspace = {_ws!r}\n"
    "fem = Path(workspace) / 'fem' / 'doc'\n"
    "record = json.loads((fem / 'record.json').read_text(encoding='utf-8'))\n"
)


def _build_record(tmp_path) -> str:
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run(
        "create_box",
        {"document_id": "doc", "workspace": workspace, "object_name": "B",
         "length": 10, "width": 8, "height": 6},
    )
    r_prep = bridge.run(
        "thermal_prepare",
        {"document_id": "doc", "object_name": "B", "workspace": workspace,
         "cold_face": "Face1", "cold_temperature": 300.0,
         "hot_face": "Face2", "hot_temperature": 400.0,
         "conductivity": 50.0, "mesh_size": 2.0},
    )
    assert r_prep.get("success") is True, r_prep.get("error")
    r_mesh = bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
    assert r_mesh.get("success") is True, r_mesh.get("error")
    return workspace


@requires_freecad
def test_real_calculix_success(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "asm = _thermal_assemble_solve_input(record, workspace)\n"
        "sol = _thermal_execute_solver(asm['deck'], str(fem), asm['generation'])\n"
        "assert sol['ok'] is True, sol\n"
        "assert sol['solver'] == 'calculix'\n"
        "assert sol['solver_return_code'] == 0, sol\n"
        "frd = Path(sol['frd_path'])\n"
        "assert frd.is_file() and frd.stat().st_size > 0, sol\n"
        "assert sol['frd_size'] > 0 and sol['frd_checksum'], sol\n"
        "assert Path(sol['deck_path']).name == 'deck.r1.inp', sol['deck_path']\n"
        "assert Path(sol['frd_path']).name == 'deck.r1.frd'\n"
        "assert len(sol['stdout']) <= 4000 and len(sol['stderr']) <= 4000\n"
        "root = fem.resolve()\n"
        "for p in (sol['deck_path'], sol['frd_path']):\n"
        " assert Path(p).resolve().relative_to(root)\n"
        "if sol.get('dat_path'):\n"
        " assert Path(sol['dat_path']).resolve().relative_to(root)\n"
        "for suffix in ('.sta', '.cvg', '.12d'):\n"
        " assert not (fem / ('deck.r1' + suffix)).exists(), suffix\n"
        "assert not (fem / 'spooles.out').exists()\n"
        f"print('{_MARKER}')\n"
    )
    code = _PRELUDE.format(_src=_SRC, _ws=workspace) + body
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)


@requires_freecad
def test_real_calculix_frd_parsed(tmp_path):
    # Generate a real CalculiX 2.2 FRD in tmp_path and parse it in the same
    # child before cleanup. No machine-specific artifact is used.
    workspace = _build_record(tmp_path)
    body = (
        "asm = _thermal_assemble_solve_input(record, workspace)\n"
        "sol = _thermal_execute_solver(asm['deck'], str(fem), asm['generation'])\n"
        "assert sol['ok'] is True, sol\n"
        "from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd\n"
        "expected = sorted(asm['mesh']['nodes'].keys())\n"
        "res = _thermal_parse_frd(sol['frd_path'], expected)\n"
        "res2 = _thermal_parse_frd(sol['frd_path'], expected)\n"
        "assert res == res2\n"
        "assert set(res['temperatures']) == set(expected)\n"
        "assert set(res['flux']) == set(expected)\n"
        "assert len(res['temperatures']) == len(expected) == asm['mesh']['node_count']\n"
        "assert all(isinstance(v, float) and v == v and abs(v) != float('inf')\n"
        "           for v in res['temperatures'].values())\n"
        "assert all(set(fv.keys()) == {'F1', 'F2', 'F3'} for fv in res['flux'].values())\n"
        f"print('{_MARKER}')\n"
    )
    code = _PRELUDE.format(_src=_SRC, _ws=workspace) + body
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)