"""MB-4 bounded solver logging tests (Gmsh / CalculiX stdout+stderr).

Exercises bounded head+tail capture in process_tree, atomic log publication
and provenance in fem_mesh/fem_solve/_thermal_execute_solver, failure/timeout
retention without corrupting prior successful results, truncation metadata,
and fem_inspect log integrity. Solver subprocesses are faked at the
_run_solver_with_tree seam (plus real subprocesses for process_tree capture
tests on Windows).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from freecad_mcp.freecad_bridge import runner
from freecad_mcp.freecad_bridge.process_tree import _BoundedCapture, solver_cancel_signal_name


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bare_face_geom(z=0.0, d=0.0):
    return {
        "origin": {"x": 0.0, "y": 0.0, "z": z},
        "u": {"x": 1.0, "y": 0.0, "z": 0.0},
        "v": {"x": 0.0, "y": 1.0, "z": 0.0},
        "plane": {"a": 0.0, "b": 0.0, "c": 1.0, "d": d},
        "outer_loop": {"vertices_2d": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2], [0.0, 0.0]]},
        "inner_loops": [],
        "tol": 1e-6,
    }


_BARE_MSH = """$MeshFormat
2.2 0 8
$EndMeshFormat
$Nodes
10
1 0.0 0.0 0.0
2 1.0 0.0 0.0
3 0.0 1.0 0.0
4 0.0 0.0 1.0
5 0.5 0.0 0.0
6 0.0 0.5 0.0
7 0.0 0.0 0.5
8 0.5 0.5 0.0
9 0.5 0.0 0.5
10 0.0 0.5 0.5
$EndNodes
$Elements
1
1 11 2 1 2 1 2 3 4 5 6 7 8 9 10
$EndElements
"""

_BARE_FRD = """    1C
    1UPGM               CalculiX
 -4  DISP        4    1
 -5  D1          1    2    1    0
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 1.00000E-01 0.00000E+00 0.00000E+00
 -4  STRESS      6    1
 -5  SXX         1    4    1    1
 -1         1 1.00000E+02 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00
"""


def _make_mesh_ready_record(tmp_path):
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    msh_path = fdir / "mesh.r1.msh"
    msh_path.write_text(_BARE_MSH, encoding="utf-8")
    checksum = runner._fem_mesh_file_checksum(msh_path)
    rec = dict(runner._default_canonical_record())
    rec.update({
        "document_id": "doc",
        "object_name": "B",
        "generation": 1,
        "status": "mesh_ready",
        "usable": False,
        "mesh_path": str(msh_path),
        "mesh_checksum": checksum,
        "mesh_size": 1.0,
        "element_type": "C3D10",
        "material": {"young_modulus": 210000.0, "poisson_ratio": 0.3},
        "load": {"direction": "Z", "magnitude": 100.0},
        "fixed_face": _bare_face_geom(0.0, 0.0),
        "load_face": _bare_face_geom(1.0, -1.0),
        "analysis_state": {
            "generation": 1, "status": "mesh_ready", "usable": False,
            "mesh_generation": 1, "solve_generation": None,
        },
        "last_successful_solve": None,
    })
    canonical = fdir / "record.json"
    runner._write_canonical_record(canonical, rec)
    return fdir, canonical, msh_path


def _make_geometry_valid_record(tmp_path):
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    brep_path = fdir / "brep.r1.brep"
    brep_path.write_bytes(b"fake-brep-bytes")
    rec = dict(runner._default_canonical_record())
    rec.update({
        "document_id": "doc",
        "object_name": "B",
        "generation": 1,
        "status": "geometry_valid",
        "usable": False,
        "brep_path": str(brep_path),
        "brep_checksum": runner._fem_mesh_file_checksum(brep_path),
        "mesh_size": 1.0,
        "analysis_state": {
            "generation": 1, "status": "geometry_valid", "usable": False,
            "mesh_generation": None, "solve_generation": None, "mesh_size": 1.0,
        },
        "last_successful_mesh": {"generation": 1, "mesh_path": "prior-marker"},
        "last_successful_solve": None,
    })
    canonical = fdir / "record.json"
    runner._write_canonical_record(canonical, rec)
    return fdir, canonical, brep_path


def _fake_ccx_success(stdout="ccx-stdout-marker", stderr="ccx-stderr-marker"):
    def _run(cmd: list[str], cwd: str | None = None, timeout: float | None = None, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "-v":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.22\n", stderr="")
        stem = Path(cmd[-1]).name
        (Path(str(cwd)) / (stem + ".frd")).write_text(_BARE_FRD, encoding="utf-8")
        (Path(str(cwd)) / (stem + ".dat")).write_text("success", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=stderr)
    return _run


def _check_log_entry(entry, *, truncated, total, retained=None, outcome=None, return_code=None, max_size=None):
    path = Path(entry["path"])
    assert path.is_file()
    assert entry["size"] == path.stat().st_size
    assert entry["sha256"] == _sha256(path)
    assert entry["truncated"] is truncated
    assert entry["total_bytes"] == total
    if retained is not None:
        assert entry["retained_bytes"] == retained
    elif truncated:
        # Hard cap includes the marker: retained solver bytes plus marker
        # fits in the cap, so retained alone is strictly below the cap size.
        assert entry["retained_bytes"] < entry["size"] or entry["total_bytes"] <= entry["size"]
    if max_size is not None:
        assert entry["size"] <= max_size
    if outcome is not None:
        assert entry["outcome"] == outcome
    if return_code is not None:
        assert entry["return_code"] == return_code
    return path


# ---------------------------------------------------------------------------
# process_tree bounded capture (unit + real subprocess on Windows)
# ---------------------------------------------------------------------------

def test_bounded_capture_head_tail_accounting():
    acc = _BoundedCapture(100)
    acc.feed(b"A" * 60)
    acc.feed(b"B" * 60)
    acc.feed(b"C" * 60)
    data = acc.to_bytes()
    assert len(data) == 100
    assert data[:50] == b"A" * 50           # head preserved
    assert data[-50:] == b"C" * 50          # tail preserved
    assert b"B" not in data                 # middle discarded
    meta = acc.meta()
    assert meta == {"total_bytes": 180, "retained_bytes": 100, "head_bytes": 50,
                    "truncated": True, "error_seen": False, "no_error_seen": False}


def test_bounded_capture_under_limit_keeps_everything():
    acc = _BoundedCapture(100)
    acc.feed(b"hello ")
    acc.feed(b"world")
    assert acc.to_bytes() == b"hello world"
    assert acc.meta()["truncated"] is False
    assert acc.meta()["total_bytes"] == 11


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object path only")
def test_process_tree_bounded_capture_real_subprocess():
    from freecad_mcp.freecad_bridge.process_tree import run_with_job_object

    code = (
        "import sys;"
        "sys.stdout.write('A'*3000 + 'B'*3000);sys.stdout.flush();"
        "sys.stderr.write('err-marker');sys.stderr.flush()"
    )
    proc = run_with_job_object(
        [sys.executable, "-c", code], timeout=60, max_output_bytes=1024,
    )
    assert proc.returncode == 0
    out = proc.stdout.encode()
    assert len(out) <= 1024
    assert out.startswith(b"A" * 100)
    assert out.endswith(b"B" * 100)
    cap = proc.solver_capture
    assert cap["outcome"] == "success"
    assert cap["stdout"]["truncated"] is True
    assert cap["stdout"]["total_bytes"] == 6000
    assert cap["stdout"]["retained_bytes"] == 1024
    assert cap["stdout"]["head_bytes"] == 512
    # stdout/stderr captured separately
    assert proc.stderr == "err-marker"
    assert cap["stderr"] == {
        "total_bytes": 10, "retained_bytes": 10, "head_bytes": 10, "truncated": False,
        "error_seen": False, "no_error_seen": False,
    }


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object path only")
def test_process_tree_timeout_carries_bounded_output_and_meta():
    from freecad_mcp.freecad_bridge.process_tree import run_with_job_object

    code = "import sys,time;sys.stdout.write('start-marker');sys.stdout.flush();time.sleep(30)"
    with pytest.raises(subprocess.TimeoutExpired) as ei:
        run_with_job_object([sys.executable, "-c", code], timeout=1, max_output_bytes=1024)
    exc = ei.value
    assert "start-marker" in (exc.output or "")
    cap = getattr(exc, "solver_capture", None)
    assert cap is not None
    assert cap["outcome"] == "timeout"
    assert cap["stdout"]["total_bytes"] >= len("start-marker")
    assert cap["stdout"]["retained_bytes"] <= 1024


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object path only")
def test_process_tree_explicit_cancellation_retains_output():
    from freecad_mcp.freecad_bridge.process_tree import run_with_job_object

    code = "import sys,time;sys.stdout.write('begin-marker');sys.stdout.flush();time.sleep(30)"
    jobs = []
    holder = {}

    def _target():
        holder["proc"] = run_with_job_object(
            [sys.executable, "-c", code], timeout=60,
            job_callback=jobs.append, max_output_bytes=1024,
        )

    t = threading.Thread(target=_target)
    t.start()
    for _ in range(100):
        if jobs:
            break
        threading.Event().wait(0.05)
    assert jobs, "job callback never fired"
    threading.Event().wait(1.0)
    assert jobs[0].terminate(1) is True
    t.join(timeout=30)
    assert not t.is_alive()
    proc = holder["proc"]
    assert proc.returncode != 0
    assert "begin-marker" in proc.stdout
    assert proc.solver_capture["outcome"] == "cancelled"
    assert proc.solver_capture["stdout"]["retained_bytes"] <= 1024


# ---------------------------------------------------------------------------
# fem_solve logging
# ---------------------------------------------------------------------------

def test_fem_solve_success_publishes_logs_and_provenance(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())

    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    res = r["result"]
    logs = res["provenance"]["solver_logs"]

    out_path = _check_log_entry(
        logs["stdout"], truncated=False, total=len("ccx-stdout-marker"),
        retained=len("ccx-stdout-marker"), outcome="success", return_code=0)
    assert out_path.name == "solve.r1.stdout.log"
    assert out_path.read_text(encoding="utf-8") == "ccx-stdout-marker"
    err_path = _check_log_entry(
        logs["stderr"], truncated=False, total=len("ccx-stderr-marker"),
        retained=len("ccx-stderr-marker"), outcome="success", return_code=0)
    assert err_path.read_text(encoding="utf-8") == "ccx-stderr-marker"

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "solved" and after["usable"] is True
    assert after["last_successful_solve"]["solver_logs"] == logs
    # Complete log text is never embedded in record.json.
    record_text = canonical.read_text(encoding="utf-8")
    assert "ccx-stdout-marker" not in record_text
    assert "ccx-stderr-marker" not in record_text
    # Temp run dir cleaned up.
    assert not [p for p in fdir.iterdir() if p.is_dir() and p.name.startswith("fem_solve_")]

    insp = runner._op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})
    assert insp.get("ok") is True
    assert insp["result"]["artifacts"]["solver_stdout_log"]["checksum_match"] is True
    assert insp["result"]["artifacts"]["solver_stderr_log"]["checksum_match"] is True


def test_fem_solve_empty_output_logs(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success(stdout="", stderr=""))

    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    logs = r["result"]["provenance"]["solver_logs"]
    empty_sha = hashlib.sha256(b"").hexdigest()
    for stream in ("stdout", "stderr"):
        entry = logs[stream]
        assert entry["size"] == 0 and entry["sha256"] == empty_sha
        assert entry["truncated"] is False and entry["total_bytes"] == 0


def test_fem_solve_truncation_metadata_and_marker(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_SOLVER_LOG_MAX_BYTES", 1024)
    big = "A" * 5000 + "B" * 5000
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success(stdout=big, stderr=""))

    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    entry = r["result"]["provenance"]["solver_logs"]["stdout"]
    path = _check_log_entry(entry, truncated=True, total=10000, retained=None,
                            outcome="success", max_size=1024)
    content = path.read_text(encoding="utf-8")
    assert content.startswith("A" * 100)
    assert content.endswith("B" * 100)
    assert "solver output truncated" in content
    assert "10000 bytes" in content
    assert "%d bytes omitted" % (10000 - entry["retained_bytes"]) in content
    # HARD CAP: marker bytes are budgeted, so the final file fits the cap
    # and retained solver bytes are strictly below it.
    assert entry["size"] <= 1024
    assert entry["retained_bytes"] < 1024
    assert entry["head_bytes"] + entry["tail_bytes"] == entry["retained_bytes"]
    assert entry["head_bytes"] >= 400 and entry["tail_bytes"] >= 400


def test_fem_solve_nonzero_preserves_prior_and_retains_failed_logs(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    # Seed a prior successful solve whose logs must survive the failed retry.
    prior_out = fdir / "solve.r1.stdout.log"
    prior_err = fdir / "solve.r1.stderr.log"
    prior_out.write_text("prior-stdout", encoding="utf-8")
    prior_err.write_text("prior-stderr", encoding="utf-8")
    prior_logs = {
        "stdout": {"path": str(prior_out), "size": prior_out.stat().st_size,
                   "sha256": _sha256(prior_out), "truncated": False,
                   "total_bytes": 12, "retained_bytes": 12, "outcome": "success", "return_code": 0},
        "stderr": {"path": str(prior_err), "size": prior_err.stat().st_size,
                   "sha256": _sha256(prior_err), "truncated": False,
                   "total_bytes": 12, "retained_bytes": 12, "outcome": "success", "return_code": 0},
    }
    rec = runner._read_canonical_record(canonical)
    rec["status"] = "solved"
    rec["usable"] = True
    rec["analysis_state"]["solve_generation"] = 1
    rec["last_successful_solve"] = {
        "generation": 1, "solver_version": "old", "solver_logs": prior_logs,
        "deck_checksum": rec.get("mesh_checksum"),
    }
    runner._write_canonical_record(canonical, rec)

    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")

    def _fail_run(cmd, cwd=None, timeout=None, **kwargs):
        return subprocess.CompletedProcess(cmd, 3, stdout="out-boom", stderr="fatal-boom-marker")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _fail_run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_failed"
    assert "fatal-boom-marker" not in r.get("error", "")

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "solved" and after["usable"] is True
    assert after["last_successful_solve"]["solver_version"] == "old"
    assert after["last_successful_solve"]["solver_logs"] == prior_logs
    assert prior_out.read_text(encoding="utf-8") == "prior-stdout"
    assert prior_err.read_text(encoding="utf-8") == "prior-stderr"

    failed_logs = after["latest_attempt"]["solver_logs"]
    _check_log_entry(failed_logs["stderr"], truncated=False, total=len("fatal-boom-marker"),
                     retained=len("fatal-boom-marker"), outcome="failed", return_code=3)
    assert Path(failed_logs["stderr"]["path"]).name == "solve.r1.failed.stderr.log"
    assert Path(failed_logs["stderr"]["path"]).read_text(encoding="utf-8") == "fatal-boom-marker"
    assert after["latest_attempt"]["outcome"] == "failed"
    assert after["latest_attempt"]["return_code"] == 3
    assert "fatal-boom-marker" not in canonical.read_text(encoding="utf-8")
    assert not [p for p in fdir.iterdir() if p.is_dir() and p.name.startswith("fem_solve_")]

    insp = runner._op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})
    arts = insp["result"]["artifacts"]
    assert arts["solver_stderr_log"]["checksum_match"] is True
    assert arts["latest_attempt_stderr_log"]["exists"] is True
    assert arts["latest_attempt_stderr_log"]["checksum_match"] is True


def test_fem_solve_timeout_retains_logs_and_preserves(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    rec = runner._read_canonical_record(canonical)
    rec["last_successful_solve"] = {"generation": 1, "solver_version": "old"}
    runner._write_canonical_record(canonical, rec)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")

    def _timeout_run(cmd, cwd=None, timeout=None, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout or 300, output="partial-out", stderr="partial-err")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _timeout_run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_timeout"

    after = runner._read_canonical_record(canonical)
    assert after["last_successful_solve"]["solver_version"] == "old"
    assert after["status"] == "mesh_ready"
    logs = after["latest_attempt"]["solver_logs"]
    assert after["latest_attempt"]["outcome"] == "timeout"
    assert after["latest_attempt"]["return_code"] is None
    _check_log_entry(logs["stdout"], truncated=False, total=len("partial-out"),
                     retained=len("partial-out"), outcome="timeout")
    assert Path(logs["stdout"]["path"]).name == "solve.r1.failed.stdout.log"
    assert Path(logs["stderr"]["path"]).read_text(encoding="utf-8") == "partial-err"
    assert not [p for p in fdir.iterdir() if p.is_dir() and p.name.startswith("fem_solve_")]


# ---------------------------------------------------------------------------
# fem_mesh (Gmsh) logging
# ---------------------------------------------------------------------------

def test_fem_mesh_success_publishes_logs(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")

    def _gmsh_run(cmd, cwd=None, timeout=None, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="4.13.0\n", stderr="")
        msh_out = Path(cmd[-1])
        msh_out.write_text(_BARE_MSH, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="gmsh-out-marker", stderr="gmsh-err-marker")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _gmsh_run)
    # Version probe must not spawn anything real for the fake binary name.
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")

    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    logs = r["result"]["solver_logs"]
    out_path = _check_log_entry(logs["stdout"], truncated=False, total=len("gmsh-out-marker"),
                                retained=len("gmsh-out-marker"), outcome="success", return_code=0)
    assert out_path.name == "mesh.r1.stdout.log"
    assert out_path.read_text(encoding="utf-8") == "gmsh-out-marker"
    assert Path(logs["stderr"]["path"]).read_text(encoding="utf-8") == "gmsh-err-marker"

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "mesh_ready"
    assert after["solver_logs"] == logs
    assert after["last_successful_mesh"]["solver_logs"] == logs
    assert "gmsh-out-marker" not in canonical.read_text(encoding="utf-8")

    insp = runner._op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})
    assert insp["result"]["artifacts"]["mesh_stdout_log"]["checksum_match"] is True
    assert insp["result"]["artifacts"]["mesh_stderr_log"]["checksum_match"] is True


def test_fem_mesh_nonzero_truncates_and_preserves_record(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")
    monkeypatch.setattr(runner, "_SOLVER_LOG_MAX_BYTES", 1024)

    def _gmsh_fail(cmd, cwd=None, timeout=None, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="4.13.0\n", stderr="")
        return subprocess.CompletedProcess(cmd, 3, stdout="", stderr="E" * 10000)

    monkeypatch.setattr(runner, "_run_solver_with_tree", _gmsh_fail)
    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "gmsh_failed"
    assert "E" * 100 not in r.get("error", "")

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "geometry_valid"
    assert after["last_successful_mesh"] == {"generation": 1, "mesh_path": "prior-marker"}
    logs = after["latest_attempt"]["solver_logs"]
    assert after["latest_attempt"]["outcome"] == "failed"
    path = _check_log_entry(logs["stderr"], truncated=True, total=10000, retained=None,
                            outcome="failed", return_code=3, max_size=1024)
    content = path.read_text(encoding="utf-8")
    assert content.startswith("E" * 40)
    assert "solver output truncated" in content
    assert "E" * 100 not in canonical.read_text(encoding="utf-8")


def test_fem_mesh_timeout_retains_logs(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")

    def _gmsh_timeout(cmd, cwd=None, timeout=None, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="4.13.0\n", stderr="")
        raise subprocess.TimeoutExpired(cmd, timeout or 300, output="gmsh-partial-out", stderr="")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _gmsh_timeout)
    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "gmsh_timeout"

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "geometry_valid"
    assert after["latest_attempt"]["outcome"] == "timeout"
    logs = after["latest_attempt"]["solver_logs"]
    assert Path(logs["stdout"]["path"]).read_text(encoding="utf-8") == "gmsh-partial-out"
    _check_log_entry(logs["stdout"], truncated=False, total=len("gmsh-partial-out"),
                     retained=len("gmsh-partial-out"), outcome="timeout")


# ---------------------------------------------------------------------------
# thermal _thermal_execute_solver logging
# ---------------------------------------------------------------------------

def test_thermal_execute_success_and_failure_attempt_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx-fake")

    def _ok(cmd: list[str], cwd: str | None = None, timeout: float | None = None, **kwargs):
        stem = Path(cmd[1]).name
        (Path(str(cwd)) / (stem + ".frd")).write_text("FRD", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="th-out-1", stderr="th-err-1")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _ok)
    sol = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert sol["ok"] is True
    assert sol["outcome"] == "success"
    out1 = _check_log_entry(sol["solver_logs"]["stdout"], truncated=False, total=len("th-out-1"),
                            retained=len("th-out-1"), outcome="success", return_code=0)
    assert out1.name == "deck.r1.stdout.log"
    assert out1.read_text(encoding="utf-8") == "th-out-1"
    first_content = out1.read_bytes()

    def _fail(cmd, cwd=None, timeout=None, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="th-out-2", stderr="th-err-2")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _fail)
    sol2 = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert sol2["ok"] is False
    assert sol2["error_code"] == "solver_failed"
    assert sol2["outcome"] == "failed"
    out2 = _check_log_entry(sol2["solver_logs"]["stdout"], truncated=False, total=len("th-out-2"),
                            retained=len("th-out-2"), outcome="failed", return_code=1)
    assert out2.name == "deck.r1.a2.stdout.log"
    assert out2.read_text(encoding="utf-8") == "th-out-2"
    # First attempt's logs untouched by the failed second attempt.
    assert out1.read_bytes() == first_content


def test_thermal_execute_timeout_truncated_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx-fake")
    monkeypatch.setattr(runner, "_SOLVER_LOG_MAX_BYTES", 1024)

    def _timeout(cmd, cwd=None, timeout=None, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout or 400, output="o" * 5000, stderr="e" * 5000)

    monkeypatch.setattr(runner, "_run_solver_with_tree", _timeout)
    sol = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert sol["ok"] is False
    assert sol["error_code"] == "solver_timeout"
    assert sol["outcome"] == "timeout"
    assert len(sol["stdout"]) <= 4000 and len(sol["stderr"]) <= 4000
    path = _check_log_entry(sol["solver_logs"]["stderr"], truncated=True, total=5000,
                            retained=None, outcome="timeout", max_size=1024)
    content = path.read_text(encoding="utf-8")
    assert "solver output truncated" in content
    assert content.startswith("e" * 40) and content.endswith("e" * 40)


def test_solver_log_publish_leaves_no_temp_files(tmp_path):
    logs = runner._publish_solver_logs(
        tmp_path, "solve.r9", "out", "err", None, return_code=0, outcome="success")
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".solver-log-")]
    assert leftovers == []
    assert (tmp_path / "solve.r9.stdout.log").read_text(encoding="utf-8") == "out"
    assert logs["stdout"]["sha256"] == _sha256(tmp_path / "solve.r9.stdout.log")


# ---------------------------------------------------------------------------
# Remediation (Fusion judge round 1): streaming flags, byte fidelity,
# hard cap incl. marker, fail-closed runner, transactional preservation,
# mandatory thermal logs, inspect integrity, cooperative cancellation.
# ---------------------------------------------------------------------------

def test_bounded_capture_streaming_error_in_discarded_middle():
    acc = _BoundedCapture(100)
    acc.feed(b"A" * 60)
    acc.feed(b" ERROR disk exploded ")
    acc.feed(b"C" * 60)
    meta = acc.meta()
    assert meta["error_seen"] is True
    assert meta["no_error_seen"] is False
    # The ERROR token itself was discarded from retained head+tail.
    assert b"ERROR" not in acc.to_bytes()


def test_bounded_capture_error_token_split_across_chunks():
    acc = _BoundedCapture(1024)
    acc.feed(b"prefix ER")
    acc.feed(b"ROR: something failed")
    acc.feed(b" suffix")
    assert acc.meta()["error_seen"] is True


def test_bounded_capture_no_error_token_clears_error():
    acc = _BoundedCapture(1024)
    acc.feed(b"initialization ERROR check ... NO ERROR found")
    meta = acc.meta()
    assert meta["error_seen"] is True
    assert meta["no_error_seen"] is True


def test_bounded_capture_split_multibyte_preserved():
    acc = _BoundedCapture(1024)
    encoded = "café-Δelta".encode("utf-8")
    acc.feed(encoded[:4])   # split inside the multi-byte é sequence
    acc.feed(encoded[4:])
    assert acc.to_bytes() == encoded


def test_bounded_log_content_hard_cap_includes_marker():
    cap = 1024
    content, info = runner._build_bounded_log_content(b"A" * 5000 + b"B" * 5000, None, cap)
    assert len(content) <= cap
    assert info["truncated"] is True
    assert info["total_bytes"] == 10000
    assert info["retained_bytes"] < cap
    # Exact-cap input is not truncated.
    exact = b"X" * cap
    content2, info2 = runner._build_bounded_log_content(exact, None, cap)
    assert content2 == exact and info2["truncated"] is False
    # Cap+1 input truncates to at most the cap.
    over = b"Y" * (cap + 1)
    content3, info3 = runner._build_bounded_log_content(over, None, cap)
    assert len(content3) <= cap and info3["truncated"] is True


def test_run_solver_with_tree_fails_closed_without_runner(monkeypatch):
    monkeypatch.setattr(runner, "_get_process_tree_runner", lambda: (None, False))
    with pytest.raises(RuntimeError, match="unbounded"):
        runner._run_solver_with_tree(["ccx", "deck"], cwd=".", timeout=5)


def test_fem_solve_stream_error_flag_triggers_solver_error(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")

    def _run(cmd, cwd=None, timeout=None, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "-v":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.22\n", stderr="")
        stem = Path(cmd[-1]).name
        (Path(str(cwd)) / (stem + ".frd")).write_text(_BARE_FRD, encoding="utf-8")
        (Path(str(cwd)) / (stem + ".dat")).write_text("no error text here", encoding="utf-8")
        proc = subprocess.CompletedProcess(
            cmd, 0, stdout="A" * 400, stderr="")
        # Retained text hides the ERROR (discarded middle); streaming flags see it.
        setattr(proc, "solver_capture", {
            "outcome": "success",
            "stdout": {"total_bytes": 9000, "retained_bytes": 800, "head_bytes": 400,
                       "truncated": True, "error_seen": True, "no_error_seen": False},
            "stderr": {"total_bytes": 0, "retained_bytes": 0, "head_bytes": 0,
                       "truncated": False, "error_seen": False, "no_error_seen": False},
        })
        setattr(proc, "solver_capture_bytes", {"stdout": b"A" * 800, "stderr": b""})
        return proc

    monkeypatch.setattr(runner, "_run_solver_with_tree", _run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_solver_error"
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "mesh_ready"
    assert after["latest_attempt"]["outcome"] == "failed"
    assert after["latest_attempt"]["solver_logs"]["stdout"]["outcome"] == "failed"
    # Process actually exited 0; capture metadata is the process truth.
    assert after["latest_attempt"]["solver_logs"]["stdout"]["process_outcome"] == "success"
    assert Path(after["latest_attempt"]["solver_logs"]["stdout"]["path"]).is_file()


def test_fem_solve_raw_bytes_byte_fidelity(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    raw_out = b"\xff\xfe invalid \xc3\x28 utf8 \xe2\x82\xac end"

    def _run(cmd, cwd=None, timeout=None, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "-v":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.22\n", stderr="")
        stem = Path(cmd[-1]).name
        (Path(str(cwd)) / (stem + ".frd")).write_text(_BARE_FRD, encoding="utf-8")
        (Path(str(cwd)) / (stem + ".dat")).write_text("success", encoding="utf-8")
        proc = subprocess.CompletedProcess(
            cmd, 0,
            stdout=raw_out.decode("utf-8", errors="replace"),
            stderr=raw_out.decode("utf-8", errors="replace"))
        setattr(proc, "solver_capture_bytes", {"stdout": raw_out, "stderr": raw_out})
        return proc

    monkeypatch.setattr(runner, "_run_solver_with_tree", _run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    logs = r["result"]["provenance"]["solver_logs"]
    for stream in ("stdout", "stderr"):
        data = Path(logs[stream]["path"]).read_bytes()
        assert data == raw_out
        assert logs[stream]["sha256"] == hashlib.sha256(raw_out).hexdigest()
        assert logs[stream]["size"] == len(raw_out)


def test_fem_solve_passes_cancel_signal_and_clears_stale(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setenv("FREECAD_MCP_REQUEST_ID", "req-123")
    # Stale signals of other requests/op eras are ignored, never deleted.
    (fdir / "cancel.signal").write_text("stale-plain", encoding="utf-8")
    (fdir / "cancel.other.signal").write_text("stale-other", encoding="utf-8")
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    seen = {}

    def _run(cmd, cwd=None, timeout=None, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "-v":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.22\n", stderr="")
        seen["cancel_signal_path"] = kwargs.get("cancel_signal_path")
        seen["stale_plain_kept"] = (fdir / "cancel.signal").read_text(encoding="utf-8") == "stale-plain"
        seen["own_signal_absent"] = not Path(str(kwargs.get("cancel_signal_path"))).exists()
        stem = Path(cmd[-1]).name
        (Path(str(cwd)) / (stem + ".frd")).write_text(_BARE_FRD, encoding="utf-8")
        (Path(str(cwd)) / (stem + ".dat")).write_text("success", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    assert seen["cancel_signal_path"] is not None
    assert Path(seen["cancel_signal_path"]).name == solver_cancel_signal_name("req-123")
    assert Path(seen["cancel_signal_path"]).parent == fdir
    assert seen["stale_plain_kept"] is True
    assert seen["own_signal_absent"] is True
    assert not (fdir / solver_cancel_signal_name("req-123")).exists()
    assert (fdir / "cancel.signal").read_text(encoding="utf-8") == "stale-plain"
    assert (fdir / "cancel.other.signal").read_text(encoding="utf-8") == "stale-other"


def test_fem_mesh_garbage_output_preserves_prior_canonical_mesh(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    msh_path = fdir / "mesh.r1.msh"
    msh_path.write_text("PRIOR-MESH-CONTENT", encoding="utf-8")
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")

    def _gmsh_garbage(cmd, cwd=None, timeout=None, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="4.13.0\n", stderr="")
        Path(cmd[-1]).write_text("garbage not a mesh", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="gmsh-ran", stderr="")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _gmsh_garbage)
    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert msh_path.read_text(encoding="utf-8") == "PRIOR-MESH-CONTENT"
    assert not [p for p in fdir.iterdir() if p.name.endswith(".staging.msh")]
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "geometry_valid"
    assert after["latest_attempt"]["solver_logs"]["stdout"]["path"]
    # Zero-exit process, failed operation: entries carry operation outcome
    # failed while process_outcome retains the captured success.
    logs = after["latest_attempt"]["solver_logs"]
    assert after["latest_attempt"]["outcome"] == "failed"
    for stream in ("stdout", "stderr"):
        assert logs[stream]["outcome"] == "failed", stream
        assert logs[stream]["process_outcome"] == "success", stream
    resp_logs = r["solver_logs"]
    assert resp_logs["stdout"]["outcome"] == "failed"


def test_fem_mesh_no_output_logs_carry_failed_outcome(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")

    def _gmsh_no_output(cmd, cwd=None, timeout=None, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="4.13.0\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="gmsh-ran", stderr="")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _gmsh_no_output)
    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error") == "gmsh produced no mesh output"
    after = runner._read_canonical_record(canonical)
    logs = after["latest_attempt"]["solver_logs"]
    assert after["latest_attempt"]["outcome"] == "failed"
    for stream in ("stdout", "stderr"):
        assert logs[stream]["outcome"] == "failed", stream
        assert logs[stream]["process_outcome"] == "success", stream


def test_fem_solve_log_publish_failure_preserves_prior_artifacts(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    prior = {
        "solve.r1.inp": b"PRIOR-DECK",
        "solve.r1.frd": b"PRIOR-FRD",
        "solve.r1.dat": b"PRIOR-DAT",
    }
    for name, data in prior.items():
        (fdir / name).write_bytes(data)
    rec = runner._read_canonical_record(canonical)
    rec["status"] = "solved"
    rec["usable"] = True
    rec["analysis_state"]["solve_generation"] = 1
    rec["last_successful_solve"] = {"generation": 1, "solver_version": "old"}
    runner._write_canonical_record(canonical, rec)

    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())

    def _boom(*args, **kwargs):
        raise OSError("publish boom")

    monkeypatch.setattr(runner, "_publish_solver_logs", _boom)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "solver_log_publish_failed"
    for name, data in prior.items():
        assert (fdir / name).read_bytes() == data
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "solved" and after["usable"] is True
    assert after["last_successful_solve"]["solver_version"] == "old"
    assert not [p for p in fdir.iterdir() if p.is_dir() and p.name.startswith("fem_solve_")]


def test_thermal_execute_success_requires_published_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx-fake")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())

    def _boom(*args, **kwargs):
        raise OSError("publish boom")

    monkeypatch.setattr(runner, "_publish_solver_logs", _boom)
    sol = runner._thermal_execute_solver("*NODE\n", str(tmp_path), 1)
    assert sol["ok"] is False
    assert sol["error_code"] == "solver_log_publish_failed"
    assert sol["solver_logs"] is None
    assert sol["log_publish_error"]
    assert sol["process_outcome"] == "success"


def test_fem_inspect_log_tamper_delete_and_readonly(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    log_path = Path(r["result"]["provenance"]["solver_logs"]["stdout"]["path"])

    record_before = canonical.read_bytes()
    insp = runner._op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})
    assert insp["result"]["artifacts"]["solver_stdout_log"]["checksum_match"] is True
    # Inspect is read-only: record bytes unchanged.
    assert canonical.read_bytes() == record_before

    with log_path.open("ab") as fh:
        fh.write(b"tamper")
    insp2 = runner._op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})
    art = insp2["result"]["artifacts"]["solver_stdout_log"]
    assert art["exists"] is True and art["checksum_match"] is False

    log_path.unlink()
    insp3 = runner._op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})
    art3 = insp3["result"]["artifacts"]["solver_stdout_log"]
    assert art3["exists"] is False and art3["checksum_match"] is False
    assert canonical.read_bytes() == record_before


def test_bridge_cooperative_cancel_finalizes_without_hard_terminate(tmp_path, monkeypatch):
    import uuid

    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge

    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True)
    monkeypatch.setattr(FreeCadBridge, "_cooperative_cancel_grace_seconds", 5.0)

    def _hard_terminate(*args, **kwargs):
        raise AssertionError("hard termination must not be used")

    monkeypatch.setattr(
        "freecad_mcp.freecad_bridge.process_tree.terminate_process_tree", _hard_terminate)
    request_id = str(uuid.uuid4())
    with FreeCadBridge._registry_lock:
        FreeCadBridge._running_operations[request_id] = {
            "pid": 424242, "op": "fem_solve",
            "params": {"workspace": str(tmp_path), "document_id": "doc"},
        }

    def _finalize():
        sig = fdir / solver_cancel_signal_name(request_id)
        for _ in range(200):
            if sig.is_file():
                break
            threading.Event().wait(0.02)
        # Simulate the runner consuming the cancel (rewrites the marker),
        # finalizing, and the bridge unregistering on child exit.
        sig.write_text("cancelled\n", encoding="utf-8")
        with FreeCadBridge._registry_lock:
            FreeCadBridge._running_operations.pop(request_id, None)

    t = threading.Thread(target=_finalize)
    t.start()
    try:
        result = FreeCadBridge.cancel_operation(request_id)
    finally:
        t.join(timeout=10)
    assert result.get("ok") is True
    assert result.get("cancelled") is True
    assert result.get("cooperative") is True
    # Bridge consumed and removed the marker after confirming it.
    assert not (fdir / solver_cancel_signal_name(request_id)).exists()


def test_bridge_cooperative_cancel_grace_expiry_falls_back_to_hard(tmp_path, monkeypatch):
    import uuid

    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge

    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True)
    monkeypatch.setattr(FreeCadBridge, "_cooperative_cancel_grace_seconds", 0.3)
    terminated = {"called": False}

    class _FakeJob:
        def terminate(self, exit_code=1):
            terminated["called"] = True
            return True

    request_id = str(uuid.uuid4())
    with FreeCadBridge._registry_lock:
        FreeCadBridge._running_operations[request_id] = {
            "pid": 424242, "op": "fem_solve", "job": _FakeJob(),
            "params": {"workspace": str(tmp_path), "document_id": "doc"},
        }
    result = FreeCadBridge.cancel_operation(request_id)
    assert result.get("ok") is True
    assert result.get("cancelled") is True
    assert terminated["called"] is True
    with FreeCadBridge._registry_lock:
        assert request_id not in FreeCadBridge._running_operations


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object path only")
def test_process_tree_cancel_signal_terminates_and_retains(tmp_path):
    from freecad_mcp.freecad_bridge.process_tree import run_with_job_object

    signal = tmp_path / "cancel.signal"
    code = "import sys,time;sys.stdout.write('begin-marker');sys.stdout.flush();time.sleep(30)"
    holder = {}

    def _target():
        holder["proc"] = run_with_job_object(
            [sys.executable, "-c", code], timeout=60,
            max_output_bytes=1024, cancel_signal_path=str(signal))

    t = threading.Thread(target=_target)
    t.start()
    threading.Event().wait(1.5)
    signal.write_text("cancel\n", encoding="utf-8")
    t.join(timeout=30)
    assert not t.is_alive()
    proc = holder["proc"]
    assert proc.returncode != 0
    assert "begin-marker" in proc.stdout
    assert proc.solver_capture["outcome"] == "cancelled"
    assert proc.solver_capture["stdout"]["retained_bytes"] <= 1024


def test_solver_cancel_signal_name_is_collision_resistant():
    assert solver_cancel_signal_name(None) == "cancel.signal"
    assert solver_cancel_signal_name("") == "cancel.signal"
    assert solver_cancel_signal_name("req-123") != solver_cancel_signal_name("req-123 ")
    # Punctuation-sanitized and case-only variants must not collide.
    assert solver_cancel_signal_name("req/a") != solver_cancel_signal_name("req_a")
    assert solver_cancel_signal_name("Req-ABC") != solver_cancel_signal_name("req-abc")
    # An id that sanitizes to empty still gets a scoped, distinct name.
    dots = solver_cancel_signal_name("...")
    assert dots.startswith("cancel.") and dots.endswith(".signal") and dots != "cancel.signal"
    assert dots != solver_cancel_signal_name("..")
    # Deterministic for the same id.
    assert solver_cancel_signal_name("req-123") == solver_cancel_signal_name("req-123")


# ---------------------------------------------------------------------------
# Remediation round 2 (Fusion judge): transaction boundaries, persisted
# outcome semantics, cancel races, partial-pair cleanup, joined cancel E2E.
# ---------------------------------------------------------------------------

def test_fem_mesh_install_failure_restores_prior_canonical_mesh(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    msh_path = fdir / "mesh.r1.msh"
    msh_path.write_text("PRIOR-MESH-CONTENT", encoding="utf-8")
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: "gmsh-fake")

    def _gmsh_ok(cmd, cwd=None, timeout=None, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="4.13.0\n", stderr="")
        Path(cmd[-1]).write_text(_BARE_MSH, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="gmsh-ran", stderr="")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _gmsh_ok)
    real_replace = os.replace
    state = {"failed": False}

    def _replace(src, dst, **kwargs):
        if not state["failed"] and str(src).endswith(".staging.msh") and Path(str(dst)) == msh_path:
            state["failed"] = True
            raise OSError("install boom")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", _replace)
    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert state["failed"] is True
    # Prior canonical mesh restored from backup despite failed installation.
    assert msh_path.read_text(encoding="utf-8") == "PRIOR-MESH-CONTENT"
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "geometry_valid"
    assert after["latest_attempt"]["op"] == "fem_mesh"
    assert not [p for p in fdir.iterdir() if p.name.startswith(".mesh-backup-")]
    assert not [p for p in fdir.iterdir() if p.name.endswith(".staging.msh")]


def _seed_prior_solve(tmp_path):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    prior = {
        "solve.r1.inp": b"PRIOR-DECK",
        "solve.r1.frd": b"PRIOR-FRD",
        "solve.r1.dat": b"PRIOR-DAT",
        "solve.r1.stdout.log": b"PRIOR-STDOUT-LOG",
        "solve.r1.stderr.log": b"PRIOR-STDERR-LOG",
    }
    for name, data in prior.items():
        (fdir / name).write_bytes(data)
    rec = runner._read_canonical_record(canonical)
    rec["status"] = "solved"
    rec["usable"] = True
    rec["analysis_state"]["solve_generation"] = 1
    rec["last_successful_solve"] = {"generation": 1, "solver_version": "old"}
    runner._write_canonical_record(canonical, rec)
    return fdir, canonical, prior


def test_fem_solve_rollback_failure_preserves_recovery_backup(tmp_path, monkeypatch):
    fdir, canonical, prior = _seed_prior_solve(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())

    real_write = runner._write_canonical_record
    write_state = {"failed": False}

    def _write_flaky(path, record):
        if not write_state["failed"] and Path(str(path)).name == "record.json":
            write_state["failed"] = True
            raise OSError("record write boom")
        return real_write(path, record)

    monkeypatch.setattr(runner, "_write_canonical_record", _write_flaky)
    real_replace = os.replace
    rb_state = {"failed": False}
    final_frd = fdir / "solve.r1.frd"

    def _replace(src, dst, **kwargs):
        if (not rb_state["failed"] and Path(str(src)).name.startswith(".fem-solve-backup-")
                and Path(str(dst)) == final_frd):
            rb_state["failed"] = True
            raise OSError("rollback restore boom")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", _replace)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert write_state["failed"] is True and rb_state["failed"] is True
    # Deck (restored first) is back; FRD backup survives for recovery.
    assert (fdir / "solve.r1.inp").read_bytes() == prior["solve.r1.inp"]
    backups = [p for p in fdir.iterdir() if p.name.startswith(".fem-solve-backup-")]
    assert backups, "un-restored backup must be preserved, not deleted"
    assert b"PRIOR-FRD" in b"".join(p.read_bytes() for p in backups)
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "solved"
    assert after["last_successful_solve"]["solver_version"] == "old"
    assert after["latest_attempt"]["op"] == "fem_solve"


def test_fem_solve_failed_attempt_identifies_fem_solve(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")

    def _fail_run(cmd, cwd=None, timeout=None, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "-v":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.22\n", stderr="")
        return subprocess.CompletedProcess(cmd, 3, stdout="out-boom", stderr="err-boom")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _fail_run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False and r.get("error_code") == "ccx_failed"
    after = runner._read_canonical_record(canonical)
    attempt = after["latest_attempt"]
    assert attempt["op"] == "fem_solve"
    assert attempt["status"] == "error"
    assert attempt["outcome"] == "failed"
    assert attempt["return_code"] == 3
    assert attempt["solver_logs"]["stdout"]["process_outcome"] == "failed"
    assert attempt["solver_logs"]["stdout"]["path"].endswith(".failed.stdout.log")


def test_fem_solve_timeout_attempt_identifies_fem_solve(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")

    def _timeout_run(cmd, cwd=None, timeout=None, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "-v":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.22\n", stderr="")
        raise subprocess.TimeoutExpired(cmd, timeout or 300, output="partial-out", stderr="")

    monkeypatch.setattr(runner, "_run_solver_with_tree", _timeout_run)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False and r.get("error_code") == "ccx_timeout"
    after = runner._read_canonical_record(canonical)
    attempt = after["latest_attempt"]
    assert attempt["op"] == "fem_solve"
    assert attempt["outcome"] == "timeout"
    assert attempt["solver_logs"]["stdout"]["path"].endswith(".failed.stdout.log")
    assert Path(attempt["solver_logs"]["stdout"]["path"]).read_text(encoding="utf-8") == "partial-out"


def test_fem_solve_success_retry_preserves_prior_attempt_logs(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())
    r1 = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r1.get("ok") is True, r1.get("error")
    logs1 = r1["result"]["provenance"]["solver_logs"]
    assert Path(logs1["stdout"]["path"]).name == "solve.r1.stdout.log"
    bytes1 = Path(logs1["stdout"]["path"]).read_bytes()

    r2 = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r2.get("ok") is True, r2.get("error")
    logs2 = r2["result"]["provenance"]["solver_logs"]
    assert Path(logs2["stdout"]["path"]).name == "solve.r1.a2.stdout.log"
    # Prior successful attempt logs untouched; canonical results replaced.
    assert Path(logs1["stdout"]["path"]).read_bytes() == bytes1
    after = runner._read_canonical_record(canonical)
    assert after["last_successful_solve"]["solver_logs"]["stdout"]["path"] == logs2["stdout"]["path"]


def test_solver_cancel_before_runner_start_is_not_discarded(tmp_path, monkeypatch):
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    monkeypatch.setenv("FREECAD_MCP_REQUEST_ID", "req-early")
    signal = fdir / solver_cancel_signal_name("req-early")
    signal.write_text("cancel\n", encoding="utf-8")
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_ccx_success())
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_cancelled"
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "mesh_ready"
    attempt = after["latest_attempt"]
    assert attempt["op"] == "fem_solve"
    assert attempt["outcome"] == "cancelled"
    assert attempt["solver_logs"]["stdout"]["process_outcome"] == "cancelled"
    # Consumed marker preserved for the bridge; not deleted as stale.
    assert signal.read_text(encoding="utf-8").strip() == "cancelled"


def test_log_post_write_failure_cleans_partial_pair(tmp_path, monkeypatch):
    real_write = runner._write_solver_log_file
    calls = {"n": 0}

    def _write_then_raise(path, content):
        result = real_write(path, content)
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("post-write boom")
        return result

    monkeypatch.setattr(runner, "_write_solver_log_file", _write_then_raise)
    with pytest.raises(OSError, match="post-write boom"):
        runner._publish_solver_logs(
            tmp_path, "solve.r9", "out", "err", None, return_code=0, outcome="success")
    assert not (tmp_path / "solve.r9.stdout.log").exists()
    assert not (tmp_path / "solve.r9.stderr.log").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".solver-log-")]


def test_cancel_racing_normal_completion_does_not_false_acknowledge(tmp_path, monkeypatch):
    import uuid

    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge

    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True)
    monkeypatch.setattr(FreeCadBridge, "_cooperative_cancel_grace_seconds", 5.0)
    request_id = str(uuid.uuid4())
    with FreeCadBridge._registry_lock:
        FreeCadBridge._running_operations[request_id] = {
            "pid": 424242, "op": "fem_solve",
            "params": {"workspace": str(tmp_path), "document_id": "doc"},
        }

    def _complete_normally():
        sig = fdir / solver_cancel_signal_name(request_id)
        for _ in range(200):
            if sig.is_file():
                break
            threading.Event().wait(0.02)
        # Ordinary completion: runner finally-cleanup removes the unconsumed
        # signal, then the bridge unregisters on child exit.
        sig.unlink(missing_ok=True)
        with FreeCadBridge._registry_lock:
            FreeCadBridge._running_operations.pop(request_id, None)

    t = threading.Thread(target=_complete_normally)
    t.start()
    try:
        result = FreeCadBridge.cancel_operation(request_id)
    finally:
        t.join(timeout=10)
    assert result.get("ok") is True
    assert result.get("cooperative") is True
    # Registry removal followed ordinary completion, not a consumed cancel.
    assert result.get("cancelled") is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object path only")
def test_solver_cancel_during_execution_finalizes_logs_and_record(tmp_path):
    """Joined bridge->runner cooperative cancel through the real registry,
    signal, bounded capture, log publication, and record paths.

    A deterministic fixture runner (executed by the real bridge in a real
    child process) mimics fem_solve's cancel finalization using the actual
    runner helpers; the solver subprocess sleeps until the bridge's
    cooperative cancel terminates only the solver job.
    """
    import freecad_mcp
    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge

    src = str(Path(freecad_mcp.__file__).parent.parent)
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True)
    canonical = fdir / "record.json"
    rec = dict(runner._default_canonical_record())
    rec.update({
        "document_id": "doc", "status": "mesh_ready", "usable": False,
        "last_successful_solve": {"generation": 1, "solver_version": "old"},
    })
    runner._write_canonical_record(canonical, rec)

    script = tmp_path / "fake_solver_runner.py"
    script.write_text(
        "import sys, os, json\n"
        "sys.path.insert(0, %r)\n"
        "from pathlib import Path\n"
        "from freecad_mcp.freecad_bridge import runner\n"
        "from freecad_mcp.freecad_bridge.process_tree import run_with_job_object, solver_cancel_signal_name\n"
        "req_path, resp_path = sys.argv[-2], sys.argv[-1]\n"
        "req = json.loads(Path(req_path).read_text(encoding='utf-8'))\n"
        "params = req.get('params') or {}\n"
        "rid = os.environ.get('FREECAD_MCP_REQUEST_ID') or req.get('request_id') or ''\n"
        "fdir = Path(params['workspace']) / 'fem' / params['document_id']\n"
        "fdir.mkdir(parents=True, exist_ok=True)\n"
        "signal = fdir / solver_cancel_signal_name(rid)\n"
        "(fdir / 'solver-ready.txt').write_text('ready', encoding='utf-8')\n"
        "code = \"import sys,time;sys.stdout.write('begin-marker');sys.stdout.flush();time.sleep(30)\"\n"
        "proc = run_with_job_object([sys.executable, '-c', code], timeout=60, max_output_bytes=1024, cancel_signal_path=str(signal))\n"
        "outcome = (getattr(proc, 'solver_capture', None) or {}).get('outcome')\n"
        "if outcome == 'cancelled':\n"
        "    runner._consume_cancel_signal(signal)\n"
        "logs = runner._publish_solver_logs(fdir, 'solve.r1.failed', runner._solver_stream_bytes(proc, 'stdout'), runner._solver_stream_bytes(proc, 'stderr'), runner._solver_capture_of(proc), return_code=proc.returncode, outcome=outcome)\n"
        "runner._record_failed_attempt(fdir / 'record.json', 'ccx cancelled by request', op='fem_solve', extra={'solver_logs': logs, 'outcome': outcome, 'return_code': proc.returncode})\n"
        "runner._cleanup_cancel_signal(signal)\n"
        "if outcome == 'cancelled':\n"
        "    env = {'ok': False, 'error': {'message': 'ccx cancelled by request', 'type': 'Cancelled', 'request_id': rid}}\n"
        "else:\n"
        "    env = {'ok': True, 'result': {'outcome': outcome}}\n"
        "Path(resp_path).write_text(json.dumps(env), encoding='utf-8')\n"
        % (src,),
        encoding="utf-8",
    )

    bridge = FreeCadBridge(sys.executable, timeout=120, runner_path=str(script))
    run_holder = {}

    def _run_op():
        try:
            run_holder["result"] = bridge.run(
                "fem_solve", {"document_id": "doc", "workspace": str(tmp_path)},
                request_id="joined-cancel-1")
        except Exception as exc:  # noqa: BLE001 - asserted below
            run_holder["error"] = exc

    t = threading.Thread(target=_run_op)
    t.start()
    ready = fdir / "solver-ready.txt"
    for _ in range(250):
        if ready.is_file():
            break
        threading.Event().wait(0.02)
    assert ready.is_file(), "fixture runner did not start"
    threading.Event().wait(1.0)
    cancel_result = bridge.cancel_operation("joined-cancel-1")
    t.join(timeout=30)
    assert not t.is_alive()
    assert cancel_result.get("ok") is True, cancel_result
    assert cancel_result.get("cooperative") is True
    assert cancel_result.get("cancelled") is True
    assert "error" in run_holder  # cancelled op surfaces as an operation error

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "mesh_ready"
    assert after["last_successful_solve"]["solver_version"] == "old"
    attempt = after["latest_attempt"]
    assert attempt["op"] == "fem_solve"
    assert attempt["outcome"] == "cancelled"
    logs = attempt["solver_logs"]
    assert Path(logs["stdout"]["path"]).is_file()
    assert "begin-marker" in Path(logs["stdout"]["path"]).read_text(encoding="utf-8")
    assert logs["stdout"]["process_outcome"] == "cancelled"
    assert not [p for p in fdir.iterdir() if p.name.startswith("cancel.")]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object path only")
def test_solver_cancel_during_fem_solve_dispatch_finalizes_logs_and_record(tmp_path):
    """Joined cooperative cancel through the REAL _op_fem_solve dispatch.

    The child process is the real bridge-launched runner path
    (handle_request -> OPERATIONS -> _op_fem_solve); only CalculiX
    discovery/execution is substituted with a deterministic sleeping
    Python subprocess at the _run_solver_with_tree seam, which still runs
    through the real bounded Job Object capture.
    """
    import freecad_mcp
    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge

    src = str(Path(freecad_mcp.__file__).parent.parent)
    fdir, canonical, _ = _make_mesh_ready_record(tmp_path)
    rec = runner._read_canonical_record(canonical)
    rec["last_successful_solve"] = {"generation": 1, "solver_version": "old"}
    runner._write_canonical_record(canonical, rec)
    ready = fdir / "solver-ready.txt"

    sleep_code = (
        "import sys,time;"
        "open(__READY_REPR__, 'w').write('ready');"
        "sys.stdout.write('begin-marker');sys.stdout.flush();time.sleep(30)"
    )
    script = tmp_path / "real_dispatch_runner.py"
    script.write_text(
        "import sys, os, json, subprocess\n"
        "sys.path.insert(0, __SRC_REPR__)\n"
        "from pathlib import Path\n"
        "from freecad_mcp.freecad_bridge import runner\n"
        "from freecad_mcp.freecad_bridge import process_tree\n"
        "SLEEP_CODE = __SLEEP_REPR__\n"
        "def _fake_run(cmd, cwd=None, timeout=None, max_output_bytes=None, cancel_signal_path=None, **kwargs):\n"
        "    if '-v' in cmd:\n"
        "        return subprocess.CompletedProcess(cmd, 0, stdout='fake-ccx 2.20\\n', stderr='')\n"
        "    return process_tree.run_with_job_object([sys.executable, '-c', SLEEP_CODE], cwd=cwd, timeout=timeout, max_output_bytes=max_output_bytes, cancel_signal_path=cancel_signal_path)\n"
        "runner._fem_find_ccx = lambda: sys.executable\n"
        "runner._run_solver_with_tree = _fake_run\n"
        "req_path, resp_path = sys.argv[-2], sys.argv[-1]\n"
        "req = json.loads(Path(req_path).read_text(encoding='utf-8'))\n"
        "resp = runner.handle_request(req)\n"
        "Path(resp_path).write_text(json.dumps(resp), encoding='utf-8')\n"
        .replace("__SRC_REPR__", repr(src))
        .replace("__SLEEP_REPR__", repr(sleep_code.replace("__READY_REPR__", repr(str(ready))))),
        encoding="utf-8",
    )

    bridge = FreeCadBridge(sys.executable, timeout=120, runner_path=str(script))
    run_holder = {}

    def _run_op():
        try:
            run_holder["result"] = bridge.run(
                "fem_solve", {"document_id": "doc", "workspace": str(tmp_path)},
                request_id="joined-cancel-real-1")
        except Exception as exc:  # noqa: BLE001 - asserted below
            run_holder["error"] = exc

    t = threading.Thread(target=_run_op)
    t.start()
    for _ in range(250):
        if ready.is_file():
            break
        threading.Event().wait(0.02)
    assert ready.is_file(), "sleeping solver subprocess did not start"
    threading.Event().wait(0.5)
    cancel_result = bridge.cancel_operation("joined-cancel-real-1")
    t.join(timeout=30)
    assert not t.is_alive()
    assert cancel_result.get("ok") is True, cancel_result
    assert cancel_result.get("cooperative") is True
    assert cancel_result.get("cancelled") is True
    assert "error" in run_holder  # cancelled op surfaces as an operation error

    after = runner._read_canonical_record(canonical)
    assert after["status"] == "mesh_ready"
    assert after["last_successful_solve"]["solver_version"] == "old"
    attempt = after["latest_attempt"]
    assert attempt["op"] == "fem_solve"
    assert attempt["outcome"] == "cancelled"
    logs = attempt["solver_logs"]
    assert Path(logs["stdout"]["path"]).is_file()
    assert "begin-marker" in Path(logs["stdout"]["path"]).read_text(encoding="utf-8")
    assert logs["stdout"]["process_outcome"] == "cancelled"
    assert logs["stdout"]["outcome"] == "cancelled"
    assert not [p for p in fdir.iterdir() if p.name.startswith("cancel.")]
    assert not [p for p in fdir.iterdir() if p.is_dir() and p.name.startswith("fem_solve_")]


def test_fem_mesh_gmsh_unavailable_fails_cleanly(tmp_path, monkeypatch):
    """Deterministic gmsh-unavailable branch (M22 audit obs 1).

    The real-FreeCAD sibling test skips honestly when Gmsh is
    discoverable; this unit test verifies the unavailable behavior on
    any machine: specific error, prior lifecycle preserved, failed
    attempt attributed to fem_mesh, no mesh artifact committed.
    """
    fdir, canonical, _ = _make_geometry_valid_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_gmsh", lambda: None)
    r = runner._op_fem_mesh({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error") == "gmsh not available"
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "geometry_valid"
    assert after["latest_attempt"]["op"] == "fem_mesh"
    assert "gmsh" in after["latest_attempt"]["error"].lower()
    assert not (fdir / "mesh.r1.msh").exists()
