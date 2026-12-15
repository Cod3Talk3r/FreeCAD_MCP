"""Direct tests for the ``thermal_solve`` operation.

Exercises ``runner._op_thermal_solve`` through the established runner test
seams (hand-built canonical record in a tmp workspace, monkeypatched solver
execution / FRD parse / BREP seams) while keeping the real SPR boundary
heat-rate computation.  Solver execution itself is additionally tested
directly against ``runner._thermal_execute_solver`` with a fake CalculiX
subprocess.  No FreeCAD installation is required: the BREP read seam is
replaced with a fake ``Part`` module whose shape exposes the two faces.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from freecad_mcp.freecad_bridge import runner
from freecad_mcp.freecad_bridge import workspace as ws_mod
from freecad_mcp.tools.modeling import ThermalSolveParams, ThermalSolveResult

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_PATCH_STAT_KEYS = {
    "degrees", "node_count", "radius", "condition", "expansions", "fallbacks",
    "integration_points", "triangles", "layer", "tetrahedron_count",
    "rms_residual", "node_fallbacks", "linear_fallbacks",
    "sliver_fallbacks", "gradient_unstable_points",
    "gradient_instability_events",
}
_STAT_KEYS = {"degrees", "node_count", "radius", "condition", "layer",
              "tetrahedron_count", "rms_residual"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _kuhn_mesh(xs, ys, zs):
    """Structured Kuhn tetrahedral mesh; returns (nodes, tetrahedra)."""
    nx, ny, nz = len(xs) - 1, len(ys) - 1, len(zs) - 1

    def nid(i, j, k):
        return 1 + i + (nx + 1) * j + (nx + 1) * (ny + 1) * k

    nodes = {
        nid(i, j, k): (xs[i], ys[j], zs[k])
        for k in range(nz + 1) for j in range(ny + 1) for i in range(nx + 1)
    }
    tets = []
    tag = 1
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                for perm in itertools.permutations(range(3)):
                    verts = [(i, j, k)]
                    cur = [i, j, k]
                    for axis in perm:
                        cur = list(cur)
                        cur[axis] += 1
                        verts.append(tuple(cur))
                    tets.append({"tag": tag, "nodes": [nid(*v) for v in verts]})
                    tag += 1
    return nodes, tets, nid


def _slab():
    """10x10x10 slab (2x2x2 cells of 5 mm); cold z=0 / hot z=10 triangles."""
    coords = [0.0, 5.0, 10.0]
    nodes, tets, nid = _kuhn_mesh(coords, coords, coords)

    def face_tris(k):
        tris = []
        tag = 1000 + k
        for j in range(2):
            for i in range(2):
                a, b = nid(i, j, k), nid(i + 1, j, k)
                c, d = nid(i + 1, j + 1, k), nid(i, j + 1, k)
                tris.append((tag, [a, b, c]))
                tris.append((tag + 1, [a, c, d]))
                tag += 2
        return tris

    temps = {nid_: 300.0 + 5.0 * c[2] for nid_, c in nodes.items()}
    return nodes, tets, face_tris(0), face_tris(2), temps


def _write_record(tmp_path, generation=1, mesh_generation=1, status="mesh_ready"):
    wks = ws_mod.Workspace(root=str(tmp_path))
    fdir = ws_mod.fem_dir(wks, "doc")
    fdir.mkdir(parents=True, exist_ok=True)
    brep = ws_mod.fem_brep_path(wks, "doc", generation)
    brep.write_bytes(b"fake-brep-bytes")
    msh = fdir / ("mesh.r%d.msh" % generation)
    msh.write_bytes(b"fake-msh-bytes")
    canonical = fdir / "record.json"
    rec = dict(runner._default_canonical_record())
    rec.update({
        "document_id": "doc", "object_name": "B", "generation": generation,
        "status": status, "usable": False, "analysis_type": "thermal",
        "brep_path": str(brep), "brep_checksum": _sha256(brep),
        "mesh_path": str(msh), "mesh_checksum": _sha256(msh),
        "cold_face": {"face_subname": "Face1"},
        "hot_face": {"face_subname": "Face2"},
        "cold_temperature": 300.0, "hot_temperature": 350.0,
        "conductivity": 0.05, "mesh_size": 5.0,
        "analysis_state": {
            "generation": generation, "status": status, "usable": False,
            "mesh_generation": mesh_generation, "solve_generation": None,
        },
        "last_successful_solve": None,
    })
    runner._write_canonical_record(canonical, rec)
    return fdir, canonical, brep, msh


class _FakeFaceObj:
    def __init__(self, area=100.0):
        self.Area = area


def _attempt_stem(work_dir: Path, generation: int) -> str:
    base = "deck.r%d" % generation
    stem = base
    attempt = 1
    while (work_dir / (stem + ".inp")).exists():
        attempt += 1
        stem = "%s.a%d" % (base, attempt)
    return stem


def _make_env(monkeypatch, tmp_path):
    """Hand-built mesh_ready thermal record plus all thermal_solve seams."""
    fdir, canonical, brep, msh = _write_record(tmp_path)
    nodes, tets, cold_tris, hot_tris, temps = _slab()
    env = SimpleNamespace(
        fdir=fdir, canonical=canonical, brep=brep, msh=msh,
        nodes=nodes, tets=tets, cold_tris=cold_tris, hot_tris=hot_tris,
        temps=temps,
        state={"solver": "ok", "parse": "ok", "compute": "ok",
               "version_stdout": "CalculiX Version 2.22\n"},
        events=[], parse_calls=[], compute_calls=[], brep_reads=[],
        probe_cmds=[],
    )
    asm = {
        "deck": "fake-deck-content", "generation": 1, "msh_path": str(msh),
        "mesh": {"nodes": nodes, "tetrahedra": tets},
    }
    env.asm = asm
    real_compute = runner._thermal_compute_boundary_heat_rates

    def _assemble(record, workspace_str):
        env.events.append("assemble")
        return asm

    def _execute(deck_content, workspace_dir, generation):
        env.events.append("execute")
        work = Path(workspace_dir)
        stem = _attempt_stem(work, generation)
        deck_path = work / (stem + ".inp")
        deck_path.write_text(deck_content, encoding="utf-8")
        base = {
            "deck_path": str(deck_path),
            "solver_executable": "ccx-fake-path",
            "deck_checksum": runner._fem_mesh_file_checksum(deck_path),
            "generation": generation,
        }
        if env.state["solver"] != "ok":
            return {"ok": False, "error_code": env.state["solver"],
                    "error": "fake solver failure", **base}
        frd_path = work / (stem + ".frd")
        dat_path = work / (stem + ".dat")
        # Attempt-specific contents so a retry that wrongly overwrites the
        # retained finals is detectable byte-for-byte.
        frd_path.write_bytes(("fake-frd-%s\n" % stem).encode())
        dat_path.write_bytes(("fake-dat-%s\n" % stem).encode())
        return {
            "ok": True, "solver_return_code": 0, **base,
            "frd_path": str(frd_path), "frd_size": frd_path.stat().st_size,
            "frd_checksum": runner._fem_mesh_file_checksum(frd_path),
            "dat_path": str(dat_path), "dat_size": dat_path.stat().st_size,
            "dat_checksum": runner._fem_mesh_file_checksum(dat_path),
            "stdout": "*INFO solver banner (not a version)\nsecond line\n",
            "stderr": "",
        }

    def _parse(path, expected_nodes):
        env.events.append("parse")
        env.parse_calls.append((path, list(expected_nodes)))
        if env.state["parse"] == "fail":
            raise ValueError("bad FRD")
        return {"temperatures": temps}

    def _compute(nodes_, tets_, temperatures, conductivity,
                 cold_t, hot_t, cold_n, hot_n, cold_a, hot_a):
        env.events.append("compute")
        env.compute_calls.append(
            (nodes_, tets_, temperatures, conductivity,
             cold_t, hot_t, cold_n, hot_n, cold_a, hot_a))
        if env.state["compute"] == "fail":
            raise ValueError("spr boom")
        result = real_compute(nodes_, tets_, temperatures, conductivity,
                              cold_t, hot_t, cold_n, hot_n, cold_a, hot_a)
        if env.state["compute"] == "inf_cold":
            result = dict(result, cold_heat_rate=math.inf)
        elif env.state["compute"] == "inf_imbalance":
            result = dict(result, energy_imbalance=math.inf)
        return result

    cold_face, hot_face = _FakeFaceObj(), _FakeFaceObj()
    shape = SimpleNamespace(Face1=cold_face, Face2=hot_face,
                            isNull=lambda: False)
    normals = {id(cold_face): (0.0, 0.0, -1.0), id(hot_face): (0.0, 0.0, 1.0)}
    part_mod = types.ModuleType("Part")
    part_mod.read = lambda p: (env.brep_reads.append(p), shape)[1]
    monkeypatch.setitem(sys.modules, "Part", part_mod)
    monkeypatch.setitem(sys.modules, "FreeCAD", types.ModuleType("FreeCAD"))

    def _fake_run(cmd, cwd=None, timeout=None, **kwargs):
        if cmd and str(cmd[-1]) == "-v":
            env.probe_cmds.append(list(cmd))
            return SimpleNamespace(returncode=0,
                                   stdout=env.state["version_stdout"],
                                   stderr="")
        raise AssertionError("unexpected subprocess call: %r" % (cmd,))

    monkeypatch.setattr(runner, "_thermal_assemble_solve_input", _assemble)
    monkeypatch.setattr(runner, "_thermal_execute_solver", _execute)
    monkeypatch.setattr(runner, "_thermal_parse_frd", _parse)
    monkeypatch.setattr(runner, "_thermal_compute_boundary_heat_rates", _compute)
    monkeypatch.setattr(runner, "_thermal_brep_face_outward_normal",
                        lambda face: normals[id(face)])
    monkeypatch.setattr(
        runner, "_thermal_map_msh_to_brep_faces",
        lambda msh_, brep_, sels: {"Face1": {"entity_key": 11},
                                   "Face2": {"entity_key": 12}})
    monkeypatch.setattr(
        runner, "_thermal_read_msh_nodes_and_type9",
        lambda p: (nodes, {11: cold_tris, 12: hot_tris}))
    # Discovery returns a DIFFERENT path than the fake execution used, so
    # provenance/probe assertions prove the executed executable is captured.
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx-not-executed-path")
    monkeypatch.setattr(runner, "_run_solver_with_tree", _fake_run)
    return env


def _solve(tmp_path):
    return runner._op_thermal_solve(
        {"document_id": "doc", "workspace": str(tmp_path)})


def _inspect(tmp_path):
    r = runner._op_fem_inspect(
        {"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r
    return r["result"]


def _run_success(env, tmp_path):
    r = _solve(tmp_path)
    assert r.get("ok") is True, r
    return r["result"]


# ---------------------------------------------------------------------------
# Success: result/schema, NTEMP plumbing, signs/magnitudes, provenance
# ---------------------------------------------------------------------------

def test_thermal_solve_success_provenance_and_inspect(tmp_path, monkeypatch):
    env = _make_env(monkeypatch, tmp_path)
    result = _run_success(env, tmp_path)

    # Public result schema fields (ThermalSolveResult validates the payload).
    assert ThermalSolveResult(**result) is not None
    assert ThermalSolveParams(document_id="doc").workspace is None
    for key in ("document_id", "fem_dir", "deck_path", "record_path",
                "generation", "status", "usable", "success",
                "solve_generation", "mesh_generation", "solver_version",
                "solver_return_code", "cold_heat_rate",
                "cold_heat_rate_magnitude", "hot_heat_rate",
                "hot_heat_rate_magnitude", "energy_imbalance", "provenance"):
        assert key in result, key
    assert result["status"] == "solved" and result["usable"] is True
    assert result["success"] is True
    assert result["generation"] == 1
    assert result["solve_generation"] == 1 and result["mesh_generation"] == 1
    assert result["solver_return_code"] == 0
    # Version comes from the explicit `ccx -v` probe, not the solve banner.
    assert result["solver_version"] == "CalculiX Version 2.22"

    # Signs, magnitudes (W), and energy imbalance for the linear slab
    # (k=0.05, A=100 mm2, dT=50 K, L=10 mm -> 25 W per face).
    assert result["cold_heat_rate"] == pytest.approx(-25.0, rel=1e-6)
    assert result["hot_heat_rate"] == pytest.approx(25.0, rel=1e-6)
    assert result["cold_heat_rate_magnitude"] == pytest.approx(25.0, rel=1e-6)
    assert result["hot_heat_rate_magnitude"] == pytest.approx(25.0, rel=1e-6)
    assert result["energy_imbalance"] == pytest.approx(0.0, abs=1e-9)

    # Call sequence and parsed-NTEMP plumbing into SPR.
    assert env.events == ["assemble", "execute", "parse", "compute"]
    assert env.brep_reads == [str(env.brep)]
    assert len(env.parse_calls) == 1
    parse_path, expected_nodes = env.parse_calls[0]
    assert parse_path.endswith("deck.r1.frd")
    assert expected_nodes == sorted(env.nodes)
    assert len(env.compute_calls) == 1
    (c_nodes, c_tets, c_temps, c_k, c_cold_t, c_hot_t,
     c_cold_n, c_hot_n, c_cold_a, c_hot_a) = env.compute_calls[0]
    assert c_nodes is env.nodes and c_tets is env.tets
    assert c_temps is env.temps  # exact dict returned by the FRD parser
    assert c_k == 0.05
    assert c_cold_t == env.cold_tris and c_hot_t == env.hot_tris
    assert c_cold_n == (0.0, 0.0, -1.0) and c_hot_n == (0.0, 0.0, 1.0)
    assert c_cold_a == 100.0 and c_hot_a == 100.0

    # Canonical record is authoritative; public result agrees with it.
    record = runner._read_canonical_record(env.canonical)
    assert record["status"] == "solved" and record["usable"] is True
    assert record["analysis_state"]["solve_generation"] == 1
    assert record["analysis_state"]["mesh_generation"] == 1
    assert record["latest_attempt"]["op"] == "thermal_solve"
    assert record["latest_attempt"]["status"] == "ok"
    prov = record["last_successful_solve"]
    assert result["provenance"] == prov
    for key in ("generation", "cold_heat_rate", "cold_heat_rate_magnitude",
                "hot_heat_rate", "hot_heat_rate_magnitude",
                "energy_imbalance", "solver_version", "solver_return_code"):
        assert result[key] == prov[key], key
    assert prov["solver_executable"] == "ccx-fake-path"
    # The version probe ran the executable that executed the solve, not a
    # separately rediscovered discovery result.
    assert env.probe_cmds == [["ccx-fake-path", "-v"]]
    assert prov["engineering_reviewed"] is False
    assert prov["heat_rate_method"] == "SPR_NTEMP"

    # Retained artifacts exist; recorded path/size/checksum match the files.
    # The fem dir itself (record/BREP/mesh/deck) must survive the solve.
    for name in ("record.json", "mesh.r1.msh", "deck.r1.inp"):
        assert (env.fdir / name).is_file(), name
    for path_key, ck_key, size_key in (
            ("frd_path", "frd_checksum", "frd_size"),
            ("dat_path", "dat_checksum", "dat_size"),
            ("deck_path", "deck_checksum", None)):
        path = Path(prov[path_key])
        assert path.is_file(), path_key
        assert _sha256(path) == prov[ck_key], path_key
        if size_key:
            assert prov[size_key] == path.stat().st_size, size_key
    assert Path(prov["frd_path"]).name == "solve.r1.frd"
    assert Path(prov["dat_path"]).name == "solve.r1.dat"
    # Attempt duplicates are cleaned up; the retained deck remains.
    assert not (env.fdir / "deck.r1.frd").exists()
    assert not (env.fdir / "deck.r1.dat").exists()

    # meta.json is only a derived compatibility shim of the lifecycle fields.
    meta = json.loads((env.fdir / "meta.json").read_text(encoding="utf-8"))
    assert meta["generation"] == record["generation"] == 1
    assert meta["status"] == record["status"] == "solved"
    assert meta["usable"] == record["usable"] is True

    # SPR diagnostics are bounded aggregates, not per-quadrature payloads.
    for side in ("cold_patch_stats", "hot_patch_stats"):
        stats = prov[side]
        assert set(stats) == _PATCH_STAT_KEYS
        for stat_key in _STAT_KEYS:
            assert set(stats[stat_key]) == {"min", "max", "mean"}
        assert len(json.dumps(stats)) < 4000

    # Read-only fem_inspect: current generation, valid checksums, no mutation.
    record_bytes = env.canonical.read_bytes()
    meta_bytes = (env.fdir / "meta.json").read_bytes()
    insp = _inspect(tmp_path)
    assert insp["mesh_current"] is True
    assert insp["solve_current"] is True
    assert insp["usable"] is True
    assert insp["engineering_reviewed"] is False
    assert insp["generation"] == 1
    assert insp["mesh_generation"] == 1 and insp["solve_generation"] == 1
    for artifact in ("mesh", "deck", "frd", "dat", "brep"):
        state = insp["artifacts"][artifact]
        assert state["exists"] is True and state["checksum_match"] is True, artifact
        assert state["checksum"] == _sha256(Path(state["path"]))
    assert env.canonical.read_bytes() == record_bytes
    assert (env.fdir / "meta.json").read_bytes() == meta_bytes


def test_thermal_log_publish_failure_records_failed_operation(tmp_path, monkeypatch):
    env = _make_env(monkeypatch, tmp_path)

    def _execute_publish_failed(deck_content, workspace_dir, generation):
        env.events.append("execute")
        return {
            "ok": False,
            "error_code": "solver_log_publish_failed",
            "error": "CalculiX completed but bounded solver logs could not be published: boom",
            "return_code": 0,
            "outcome": "failed",
            "process_outcome": "success",
            "solver_logs": None,
            "log_publish_error": "boom",
            "solver_executable": "ccx-fake-path",
            "generation": generation,
        }

    monkeypatch.setattr(runner, "_thermal_execute_solver", _execute_publish_failed)
    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == "solver_log_publish_failed"
    assert r.get("solver_log_publish_error") == "boom"

    record = json.loads(env.canonical.read_text(encoding="utf-8"))
    assert record["status"] == "mesh_ready"
    attempt = record["latest_attempt"]
    assert attempt["op"] == "thermal_solve"
    assert attempt["status"] == "error"
    # Process succeeded; the operation failed. Persisted outcome is the
    # operation outcome, never the process outcome.
    assert attempt["process_outcome"] == "success"
    assert attempt["outcome"] == "failed"
    assert attempt["solver_log_publish_error"] == "boom"


def test_thermal_solve_empty_solver_version_is_unavailable(tmp_path, monkeypatch):
    env = _make_env(monkeypatch, tmp_path)
    env.state["version_stdout"] = ""
    result = _run_success(env, tmp_path)
    assert result["solver_version"] is None
    assert result["provenance"]["solver_version"] is None
    record = runner._read_canonical_record(env.canonical)
    assert record["last_successful_solve"]["solver_version"] is None
    assert result["solver_version"] != ""
    # Schema accepts the unavailable representation.
    assert ThermalSolveResult(**result).solver_version is None


# ---------------------------------------------------------------------------
# Failures: FRD parse, SPR, non-finite, solver (via _op mapping)
# ---------------------------------------------------------------------------

def _assert_unsolved_preserved(env):
    record = runner._read_canonical_record(env.canonical)
    assert record["status"] == "mesh_ready"
    assert record["usable"] is False
    assert record["last_successful_solve"] is None
    assert record["analysis_state"]["solve_generation"] is None
    assert record["latest_attempt"]["op"] == "thermal_solve"
    assert record["latest_attempt"]["status"] == "error"
    assert not (env.fdir / "solve.r1.frd").exists()


def test_thermal_solve_frd_parse_failure(tmp_path, monkeypatch):
    env = _make_env(monkeypatch, tmp_path)
    env.state["parse"] = "fail"
    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == "frd_parse_failed"
    _assert_unsolved_preserved(env)


def test_thermal_solve_spr_failure(tmp_path, monkeypatch):
    env = _make_env(monkeypatch, tmp_path)
    env.state["compute"] = "fail"
    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == "spr_failed"
    _assert_unsolved_preserved(env)


@pytest.mark.parametrize("mode,code", [
    ("inf_cold", "non_finite_heat_rate"),
    ("inf_imbalance", "non_finite_imbalance"),
])
def test_thermal_solve_non_finite_rejected(tmp_path, monkeypatch, mode, code):
    env = _make_env(monkeypatch, tmp_path)
    env.state["compute"] = mode
    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == code
    _assert_unsolved_preserved(env)


@pytest.mark.parametrize("solver_code", ["solver_failed", "solver_timeout"])
def test_thermal_solve_solver_failure_mapping(tmp_path, monkeypatch, solver_code):
    env = _make_env(monkeypatch, tmp_path)
    env.state["solver"] = solver_code
    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == solver_code
    _assert_unsolved_preserved(env)


def test_thermal_solve_not_prepared(tmp_path):
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    r = runner._op_thermal_solve(
        {"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "not_prepared"


def test_thermal_solve_stale_mesh_generation(tmp_path):
    _, canonical, _, _ = _write_record(
        tmp_path, generation=2, mesh_generation=1)
    r = runner._op_thermal_solve(
        {"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "stale_mesh_generation"
    record = runner._read_canonical_record(canonical)
    assert record["status"] == "mesh_ready"


# ---------------------------------------------------------------------------
# Failed retry preserves the previous successful record and artifacts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["solver", "frd", "spr"])
def test_thermal_solve_failed_retry_preserves_success(
        tmp_path, monkeypatch, mode):
    env = _make_env(monkeypatch, tmp_path)
    first = _run_success(env, tmp_path)
    record_before = json.loads(env.canonical.read_text(encoding="utf-8"))
    prov_before = record_before["last_successful_solve"]
    artifact_bytes = {
        key: Path(prov_before[key]).read_bytes()
        for key in ("frd_path", "dat_path", "deck_path")
    }
    assert first["cold_heat_rate"] == pytest.approx(-25.0, rel=1e-6)

    if mode == "solver":
        env.state["solver"] = "solver_failed"
        expected_code = "solver_failed"
    elif mode == "frd":
        env.state["parse"] = "fail"
        expected_code = "frd_parse_failed"
    else:
        env.state["compute"] = "fail"
        expected_code = "spr_failed"

    r = _solve(tmp_path)  # retry from status=solved must reach the solver
    assert r.get("ok") is False
    assert r.get("error_code") == expected_code

    record_after = runner._read_canonical_record(env.canonical)
    assert record_after["status"] == "solved"
    assert record_after["usable"] is True
    assert record_after["last_successful_solve"] == prov_before
    assert record_after["analysis_state"] == record_before["analysis_state"]
    assert record_after["latest_attempt"]["op"] == "thermal_solve"
    assert record_after["latest_attempt"]["status"] == "error"
    for key, data in artifact_bytes.items():
        assert Path(prov_before[key]).read_bytes() == data, key

    insp = _inspect(tmp_path)
    assert insp["mesh_current"] is True and insp["solve_current"] is True
    assert insp["usable"] is True
    assert insp["engineering_reviewed"] is False


# ---------------------------------------------------------------------------
# Failed retry during artifact publication preserves the previous success
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["frd_stage_copy", "dat_stage_copy",
                                  "record_publish"])
def test_thermal_solve_failed_retry_publication_preserves_success(
        tmp_path, monkeypatch, mode):
    """Publication failures must not overwrite/strand the previous finals.

    The retry's solver attempt produces different FRD/DAT bytes (stem-keyed),
    so any accidental replacement of the retained artifacts is detectable.
    """
    import shutil as _shutil_mod

    env = _make_env(monkeypatch, tmp_path)
    _run_success(env, tmp_path)
    record_before = json.loads(env.canonical.read_text(encoding="utf-8"))
    prov_before = record_before["last_successful_solve"]
    artifact_bytes = {
        key: Path(prov_before[key]).read_bytes()
        for key in ("frd_path", "dat_path", "deck_path")
    }

    real_copyfile = _shutil_mod.copyfile
    real_write = runner._write_canonical_record
    if mode in ("frd_stage_copy", "dat_stage_copy"):
        fail_suffix = ".frd" if mode == "frd_stage_copy" else ".dat"
        expected_code = ("frd_copy_failed" if mode == "frd_stage_copy"
                         else "dat_copy_failed")

        def _fake_copyfile(src, dst, *a, **k):
            dst = Path(dst)
            if dst.name.startswith(".thermal-stage-") and dst.suffix == fail_suffix:
                dst.write_bytes(b"PARTIAL")
                raise OSError("disk full")
            return real_copyfile(src, dst, *a, **k)

        monkeypatch.setattr(_shutil_mod, "copyfile", _fake_copyfile)
    else:
        expected_code = "artifact_publish_failed"

        def _fake_write(path, record):
            latest = record.get("latest_attempt") or {}
            if latest.get("status") == "ok":
                raise RuntimeError("record publish failed")
            return real_write(path, record)

        monkeypatch.setattr(runner, "_write_canonical_record", _fake_write)

    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == expected_code

    record_after = runner._read_canonical_record(env.canonical)
    assert record_after["status"] == "solved"
    assert record_after["usable"] is True
    assert record_after["last_successful_solve"] == prov_before
    assert record_after["analysis_state"] == record_before["analysis_state"]
    assert record_after["latest_attempt"]["op"] == "thermal_solve"
    assert record_after["latest_attempt"]["status"] == "error"
    for key, data in artifact_bytes.items():
        assert Path(prov_before[key]).read_bytes() == data, key
    leftovers = [p.name for p in env.fdir.iterdir()
                 if p.name.startswith(".thermal-")]
    assert leftovers == []

    insp = _inspect(tmp_path)
    assert insp["mesh_current"] is True and insp["solve_current"] is True
    assert insp["usable"] is True
    assert insp["engineering_reviewed"] is False


# ---------------------------------------------------------------------------
# Direct _thermal_execute_solver tests (fake CalculiX subprocess seam)
# ---------------------------------------------------------------------------

def test_thermal_solve_stage_checksum_failure_cleans_staging(
        tmp_path, monkeypatch):
    """An exception while checksumming staged files discards them.

    Covers the exceptional-preparation cleanup path: staged artifacts must
    not leak into fem_dir, and the previous success must remain intact.
    """
    env = _make_env(monkeypatch, tmp_path)
    _run_success(env, tmp_path)
    prov_before = runner._read_canonical_record(
        env.canonical)["last_successful_solve"]
    artifact_bytes = {
        key: Path(prov_before[key]).read_bytes()
        for key in ("frd_path", "dat_path", "deck_path")
    }
    real_checksum = runner._fem_mesh_file_checksum

    def _fake_checksum(path):
        if ".thermal-stage-" in str(path):
            raise RuntimeError("checksum boom")
        return real_checksum(path)

    monkeypatch.setattr(runner, "_fem_mesh_file_checksum", _fake_checksum)
    r = _solve(tmp_path)
    assert r.get("ok") is False
    assert "checksum boom" in r.get("error", "")

    record_after = runner._read_canonical_record(env.canonical)
    assert record_after["last_successful_solve"] == prov_before
    assert record_after["status"] == "solved"
    for key, data in artifact_bytes.items():
        assert Path(prov_before[key]).read_bytes() == data, key
    leftovers = [p.name for p in env.fdir.iterdir()
                 if p.name.startswith(".thermal-")]
    assert leftovers == []

    monkeypatch.setattr(runner, "_fem_mesh_file_checksum", real_checksum)
    insp = _inspect(tmp_path)
    assert insp["mesh_current"] is True and insp["solve_current"] is True
    assert insp["usable"] is True
    assert insp["engineering_reviewed"] is False

def _fake_ccx_run(mode):
    def _run(cmd, cwd=None, **kwargs):
        if mode == "timeout":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        if mode == "fail":
            return SimpleNamespace(returncode=3, stdout="", stderr="boom")
        stem = Path(cmd[1]).name
        (Path(cwd) / (stem + ".frd")).write_bytes(b"frd-out")
        (Path(cwd) / (stem + ".dat")).write_bytes(b"dat-out")
        return SimpleNamespace(returncode=0, stdout="done", stderr="")
    return _run


def test_thermal_execute_solver_success(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx-fake-path")
    import subprocess as _sp
    from types import SimpleNamespace
    from pathlib import Path
    
    def _fake_run_with_tree(cmd, cwd=None, **kwargs):
        stem = Path(cmd[1]).name
        (Path(cwd) / (stem + ".frd")).write_bytes(b"frd-out")
        (Path(cwd) / (stem + ".dat")).write_bytes(b"dat-out")
        return SimpleNamespace(returncode=0, stdout="done", stderr="")
    
    monkeypatch.setattr("freecad_mcp.freecad_bridge.process_tree.run_with_job_object", _fake_run_with_tree)
    sol = runner._thermal_execute_solver("deck-text", str(tmp_path), 1)
    assert sol["ok"] is True
    assert sol["solver_return_code"] == 0
    assert sol["solver_executable"] == "ccx-fake-path"
    assert sol["solver"] == "calculix"
    assert Path(sol["deck_path"]).read_text(encoding="utf-8") == "deck-text"
    assert Path(sol["frd_path"]).read_bytes() == b"frd-out"
    assert Path(sol["dat_path"]).read_bytes() == b"dat-out"
    assert sol["deck_checksum"] == _sha256(Path(sol["deck_path"]))
    assert sol["frd_checksum"] == _sha256(Path(sol["frd_path"]))
    assert sol["dat_checksum"] == _sha256(Path(sol["dat_path"]))
    assert sol["frd_size"] == len(b"frd-out")
    assert sol["dat_size"] == len(b"dat-out")

    # A second attempt never overwrites the first attempt's deck.
    sol2 = runner._thermal_execute_solver("deck-text-2", str(tmp_path), 1)
    assert sol2["ok"] is True
    assert Path(sol2["deck_path"]).name == "deck.r1.a2.inp"
    assert Path(sol["deck_path"]).read_text(encoding="utf-8") == "deck-text"


@pytest.mark.parametrize("mode,code", [
    ("fail", "solver_failed"),
    ("timeout", "solver_timeout"),
])
def test_thermal_execute_solver_failures(tmp_path, monkeypatch, mode, code):
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx-fake-path")
    import subprocess as _sp
    from types import SimpleNamespace
    from pathlib import Path
    
    def _fake_run_with_tree(cmd, cwd=None, **kwargs):
        if mode == "timeout":
            raise _sp.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        if mode == "fail":
            return SimpleNamespace(returncode=3, stdout="", stderr="boom")
        stem = Path(cmd[1]).name
        (Path(cwd) / (stem + ".frd")).write_bytes(b"frd-out")
        (Path(cwd) / (stem + ".dat")).write_bytes(b"dat-out")
        return SimpleNamespace(returncode=0, stdout="done", stderr="")
    
    monkeypatch.setattr("freecad_mcp.freecad_bridge.process_tree.run_with_job_object", _fake_run_with_tree)
    sol = runner._thermal_execute_solver("deck-text", str(tmp_path), 1)
    assert sol["ok"] is False
    assert sol["error_code"] == code
    assert sol["solver_executable"] == "ccx-fake-path"
    assert sol["deck_path"] and sol["deck_checksum"]


def test_thermal_execute_solver_ccx_not_found(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: None)
    with pytest.raises(ValueError, match="calculix executable not found"):
        runner._thermal_execute_solver("deck-text", str(tmp_path), 1)
