"""Real-FreeCAD + real-Gmsh tests for ``_thermal_assemble_solve_input``.

The helper reopens a BREP via ``Part.read`` and parses a Gmsh MSH, so it must
run inside the configured FreeCAD child process.  The successful-assembly case
first builds a genuine thermal record (thermal_prepare -> fem_mesh) through the
public bridge, then invokes the helper in a child that performs independent
geometric and deck assertions.  Failure cases inject disposable corruptions /
record mutations in the child and assert the helper fails closed.

Tests are skipped only when FreeCAD is not discovered.
"""

from __future__ import annotations

import json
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

_MARKER = "THERMAL_ASSEMBLY_OK"

_PRELUDE = (
    "import sys; sys.path.insert(0, {_src!r})\n"
    "import json\n"
    "from pathlib import Path\n"
    "import Part\n"
    "from freecad_mcp.freecad_bridge.runner import (\n"
    "    _thermal_assemble_solve_input,\n"
    "    _fem_mesh_file_checksum,\n"
    ")\n"
    "workspace = {_ws!r}\n"
    "fem = Path(workspace) / 'fem' / 'doc'\n"
    "record = json.loads((fem / 'record.json').read_text(encoding='utf-8'))\n"
)


def _settings() -> Settings:
    return Settings(freecad_executable=str(_DISCOVERED), freecad_timeout_seconds=120)


def _run(body: str, workspace: str) -> subprocess.CompletedProcess:
    code = _PRELUDE.format(_src=_SRC, _ws=workspace) + body
    return subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _assert_ok(proc: subprocess.CompletedProcess) -> None:
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)


def _build_record(tmp_path) -> str:
    """Produce a real thermal record (generation 1, mesh_ready) via the bridge."""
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
    assert r_mesh.get("status") == "mesh_ready"
    return workspace


# ---------------------------------------------------------------------------
# 1-3. Successful assembly: deck DC3D10 permutation, cold/hot sets, metadata.
# ---------------------------------------------------------------------------

@requires_freecad
def test_successful_assembly(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "res = _thermal_assemble_solve_input(record, workspace)\n"
        "mesh = res['mesh']\n"
        "cold = res['cold_nodes']\n"
        "hot = res['hot_nodes']\n"
        # metadata accuracy
        "assert res['document_id'] == 'doc', res['document_id']\n"
        "assert res['generation'] == record['generation'] == 1\n"
        "assert res['brep_path'].endswith('brep.r1.brep'), res['brep_path']\n"
        "assert res['msh_path'].endswith('mesh.r1.msh'), res['msh_path']\n"
        # cold/hot sets: sorted, disjoint, non-empty
        "assert cold == sorted(cold) and hot == sorted(hot)\n"
        "assert cold and hot and set(cold).isdisjoint(hot)\n"
        # independent geometric oracle (direct distToShape, not the helper)
        "shape = res['shape']\n"
        "scale = float(shape.BoundBox.DiagonalLength)\n"
        "tol = 1e-6 * max(1.0, scale)\n"
        "cf = getattr(shape, record['cold_face']['face_subname'])\n"
        "hf = getattr(shape, record['hot_face']['face_subname'])\n"
        "exp_cold = []\n"
        "exp_hot = []\n"
        "nodes = mesh['nodes']\n"
        "for tid in sorted(nodes.keys()):\n"
        " x, y, z = nodes[tid]\n"
        " v = Part.Vertex(float(x), float(y), float(z))\n"
        " if cf.distToShape(v)[0] <= tol: exp_cold.append(tid)\n"
        " if hf.distToShape(v)[0] <= tol: exp_hot.append(tid)\n"
        "assert cold == exp_cold, (cold, exp_cold)\n"
        "assert hot == exp_hot, (hot, exp_hot)\n"
        # deck DC3D10 connectivity + hardcoded Gmsh->CalculiX permutation
        "lines = res['deck'].splitlines()\n"
        "ei = lines.index('*ELEMENT, TYPE=DC3D10, ELSET=EALL')\n"
        "elems = []\n"
        "j = ei + 1\n"
        "while j < len(lines) and not lines[j].startswith('*'):\n"
        " elems.append(lines[j]); j += 1\n"
        "perm = (0, 1, 2, 3, 4, 6, 7, 5, 8, 9)\n"
        "tets = dict((t['tag'], list(t['nodes'])) for t in mesh['tetrahedra'])\n"
        "assert len(elems) == len(tets) and elems, (len(elems), len(tets))\n"
        "for line in elems:\n"
        " parts = [p.strip() for p in line.split(',')]\n"
        " tag = int(parts[0]); ids = [int(x) for x in parts[1:]]\n"
        " assert len(ids) == 10, (tag, ids)\n"
        " gmsh = tets[tag]\n"
        " assert ids == [gmsh[k] for k in perm], (tag, ids, gmsh)\n"
        "assert '*CONDUCTIVITY' in res['deck']\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 4. Stale mesh_generation.
# ---------------------------------------------------------------------------

@requires_freecad
def test_stale_mesh_generation_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['analysis_state']['mesh_generation'] = record.get('generation', 1) - 1\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected stale mesh generation failure')\n"
        "except ValueError as e:\n"
        " assert 'stale mesh generation' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 5. Wrong analysis type.
# ---------------------------------------------------------------------------

@requires_freecad
def test_wrong_analysis_type_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['analysis_type'] = 'structural'\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected analysis-type failure')\n"
        "except ValueError as e:\n"
        " assert 'not a thermal analysis record' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 6. Missing required thermal field (never silently defaulted).
# ---------------------------------------------------------------------------

@requires_freecad
def test_missing_thermal_field_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "del record['conductivity']\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected missing-field failure')\n"
        "except ValueError as e:\n"
        " assert 'missing thermal field: conductivity' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 7. Missing BREP and missing MSH artifacts.
# ---------------------------------------------------------------------------

@requires_freecad
def test_missing_brep_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['brep_path'] = ''\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected missing BREP failure')\n"
        "except ValueError as e:\n"
        " assert 'missing BREP artifact' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


@requires_freecad
def test_missing_msh_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['mesh_path'] = ''\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected missing MSH failure')\n"
        "except ValueError as e:\n"
        " assert 'missing mesh artifact' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 8. BREP checksum mismatch.
# ---------------------------------------------------------------------------

@requires_freecad
def test_brep_checksum_mismatch_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['brep_checksum'] = '0' * 64\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected BREP checksum failure')\n"
        "except ValueError as e:\n"
        " assert 'BREP checksum mismatch' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 9. MSH checksum mismatch.
# ---------------------------------------------------------------------------

@requires_freecad
def test_msh_checksum_mismatch_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['mesh_checksum'] = '0' * 64\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected MSH checksum failure')\n"
        "except ValueError as e:\n"
        " assert 'mesh checksum mismatch' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 10. Invalid/corrupt MSH (checksum updated so parsing is the failing step).
# ---------------------------------------------------------------------------

@requires_freecad
def test_corrupt_msh_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "mp = Path(record['mesh_path'])\n"
        "mp.write_text('this is not a gmsh mesh', encoding='utf-8')\n"
        "record['mesh_checksum'] = _fem_mesh_file_checksum(mp)\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected corrupt MSH failure')\n"
        "except ValueError as e:\n"
        " assert 'mesh' in str(e).lower(), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 11. Face identity mismatch propagation.
# ---------------------------------------------------------------------------

@requires_freecad
def test_face_identity_mismatch_propagates(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['cold_face']['area'] = (record['cold_face']['area'] or 0.0) + 1000.0\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected face identity failure')\n"
        "except ValueError as e:\n"
        " assert 'face_identity_mismatch' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 12. Overlapping cold/hot node sets.
# ---------------------------------------------------------------------------

@requires_freecad
def test_overlapping_cold_hot_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    body = (
        "record['hot_face'] = dict(record['cold_face'])\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected overlap failure')\n"
        "except ValueError as e:\n"
        " assert 'overlapping' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 13. Workspace path escape rejection (path traversal).
# ---------------------------------------------------------------------------

@requires_freecad
def test_workspace_path_escape_rejected(tmp_path):
    workspace = _build_record(tmp_path)
    outside = str(Path(workspace).parent / "escape.brep")
    body = (
        "record['brep_path'] = " + repr(outside) + "\n"
        "try:\n"
        " _thermal_assemble_solve_input(record, workspace)\n"
        " raise AssertionError('expected path-escape failure')\n"
        "except ValueError as e:\n"
        " assert 'BREP path escapes workspace' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))


# ---------------------------------------------------------------------------
# 14. Read-only: canonical record and meta shim bytes + mtime unchanged.
# ---------------------------------------------------------------------------

@requires_freecad
def test_read_only_record_and_meta_unchanged(tmp_path):
    workspace = _build_record(tmp_path)
    fem = Path(workspace) / "fem" / "doc"
    record_path = fem / "record.json"
    meta_path = fem / "meta.json"

    def _snap(p: Path):
        st = p.stat()
        return p.read_bytes(), st.st_mtime_ns

    rec_before = _snap(record_path)
    meta_before = _snap(meta_path)

    body = (
        "res = _thermal_assemble_solve_input(record, workspace)\n"
        "assert res['deck'] and res['cold_nodes'] and res['hot_nodes']\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(_run(body, workspace))

    assert _snap(record_path) == rec_before, "canonical record mutated"
    assert _snap(meta_path) == meta_before, "meta shim mutated"