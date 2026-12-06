"""Real CalculiX thermal boundary heat-rate benchmark.

Creates a thermal slab model, runs thermal_prepare, fem_mesh, assembles
solver input, executes actual CalculiX, parses FRD, recovers boundary
node sets from BREP, computes outward normals, and validates heat rates
against analytical solution.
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

_MARKER = "THERMAL_BOUNDARY_HEAT_RATES_OK"


def _settings() -> Settings:
    return Settings(freecad_executable=str(_DISCOVERED), freecad_timeout_seconds=180)


def _build_slab_record(tmp_path) -> str:
    """Create a 10x10x10 slab with Face1=cold(300K), Face2=hot(350K), k=0.05."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run(
        "create_box",
        {"document_id": "doc", "workspace": workspace, "object_name": "B",
         "length": 10, "width": 10, "height": 10},
    )
    r_prep = bridge.run(
        "thermal_prepare",
        {"document_id": "doc", "object_name": "B", "workspace": workspace,
         "cold_face": "Face1", "cold_temperature": 300.0,
         "hot_face": "Face2", "hot_temperature": 350.0,
         "conductivity": 0.05, "mesh_size": 0.4},
    )
    assert r_prep.get("success") is True, r_prep.get("error")
    r_mesh = bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
    assert r_mesh.get("success") is True, r_mesh.get("error")
    return workspace


@requires_freecad
def test_real_calculix_thermal_boundary_heat_rates(tmp_path):
    """
    Real CalculiX 2.22 thermal boundary heat-rate benchmark.

    Analytical: 1D slab, k=0.05 W/(mm·K), A=100 mm², ΔT=50 K, L=10 mm
    Q = k * A * ΔT / L = 0.05 * 100 * 50 / 10 = 25.0 W

    Face1 (X=0, cold=300K): outward normal = (-1, 0, 0), heat LEAVING -> Q < 0
    Face2 (X=10, hot=350K): outward normal = (1, 0, 0), heat ENTERING -> Q > 0
    """
    workspace = _build_slab_record(tmp_path)

    # Child process code: assemble, solve, parse, compute heat rates
    body = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "import FreeCAD as App\n"
        "import Part\n"
        "from freecad_mcp.freecad_bridge.runner import (\n"
        "    _thermal_assemble_solve_input,\n"
        "    _thermal_execute_solver,\n"
        "    _thermal_parse_frd,\n"
        "    _thermal_brep_face_outward_normal,\n"
        "    _thermal_compute_boundary_heat_rates,\n"
        ")\n"
        "workspace = {_ws!r}\n"
        "fem = Path(workspace) / 'fem' / 'doc'\n"
        "record = json.loads((fem / 'record.json').read_text(encoding='utf-8'))\n"
        "\n"
        "# Assemble solver input\n"
        "asm = _thermal_assemble_solve_input(record, workspace)\n"
        "\n"
        "# Execute CalculiX\n"
        "sol = _thermal_execute_solver(asm['deck'], str(fem), asm['generation'])\n"
        "assert sol['ok'] is True, sol\n"
        "assert sol['solver'] == 'calculix'\n"
        "assert sol['solver_return_code'] == 0, sol\n"
        "\n"
        "# Parse FRD\n"
        "expected_nodes = sorted(asm['mesh']['nodes'].keys())\n"
        "frd_res = _thermal_parse_frd(sol['frd_path'], expected_nodes)\n"
        "flux = frd_res['flux']\n"
        "\n"
        "# Read generation-specific BREP\n"
        "brep_path = Path(record['brep_path'])\n"
        "assert brep_path.is_file(), 'BREP not found: ' + str(brep_path)\n"
        "shape = Part.read(str(brep_path))\n"
        "assert shape is not None and not shape.isNull()\n"
        "\n"
        "# Get outward normals using the new helper\n"
        "cold_selector = record['cold_face']['face_subname']\n"
        "hot_selector = record['hot_face']['face_subname']\n"
        "cold_face_obj = getattr(shape, cold_selector)\n"
        "hot_face_obj = getattr(shape, hot_selector)\n"
        "cold_normal = _thermal_brep_face_outward_normal(cold_face_obj)\n"
        "hot_normal = _thermal_brep_face_outward_normal(hot_face_obj)\n"
        "\n"
        "# Face areas from BREP\n"
        "cold_area = float(cold_face_obj.Area)\n"
        "hot_area = float(hot_face_obj.Area)\n"
        "\n"
        "# Recover boundary node sets from mesh node coordinates (not production function)\n"
        "mesh_nodes = asm['mesh']['nodes']\n"
        "cold_nodes = [nid for nid, (x, y, z) in mesh_nodes.items() if abs(x) < 1e-6]\n"
        "hot_nodes = [nid for nid, (x, y, z) in mesh_nodes.items() if abs(x - 10.0) < 1e-6]\n"
        "\n"
        "# Compute heat rates\n"
        "hr = _thermal_compute_boundary_heat_rates(\n"
        "    flux, cold_nodes, hot_nodes, cold_area, hot_area, cold_normal, hot_normal\n"
        ")\n"
        "\n"
        "# Debug output first (before assertions)\n"
        "cold_hr = hr['cold_heat_rate']\n"
        "hot_hr = hr['hot_heat_rate']\n"
        "cold_mag = hr['cold_heat_rate_magnitude']\n"
        "hot_mag = hr['hot_heat_rate_magnitude']\n"
        "imbalance = hr['energy_imbalance']\n"
        "print('cold_heat_rate=' + str(round(cold_hr, 3)) + ' W, hot_heat_rate=' + str(round(hot_hr, 3)) + ' W', flush=True)\n"
        "print('cold_mag=' + str(round(cold_mag, 3)) + ' W, hot_mag=' + str(round(hot_mag, 3)) + ' W', flush=True)\n"
        "print('energy_imbalance=' + str(round(imbalance, 6)), flush=True)\n"
        "print('cold_normal=' + str(cold_normal) + ', hot_normal=' + str(hot_normal), flush=True)\n"
        "print('cold_area=' + str(round(cold_area, 1)) + ' mm2, hot_area=' + str(round(hot_area, 1)) + ' mm2', flush=True)\n"
        "print('cold_nodes=' + str(len(cold_nodes)) + ', hot_nodes=' + str(len(hot_nodes)), flush=True)\n"
        "if cold_nodes:\n"
        "    nid = cold_nodes[0]\n"
        "    f = flux[nid]\n"
        "    print('cold_node_flux_sample=' + str(f), flush=True)\n"
        "if hot_nodes:\n"
        "    nid = hot_nodes[0]\n"
        "    f = flux[nid]\n"
        "    print('hot_node_flux_sample=' + str(f), flush=True)\n"
        "cold_q_dot_n = sum(flux[nid]['F1']*cold_normal[0] + flux[nid]['F2']*cold_normal[1] + flux[nid]['F3']*cold_normal[2] for nid in cold_nodes) / len(cold_nodes)\n"
        "hot_q_dot_n = sum(flux[nid]['F1']*hot_normal[0] + flux[nid]['F2']*hot_normal[1] + flux[nid]['F3']*hot_normal[2] for nid in hot_nodes) / len(hot_nodes)\n"
        "print('cold_mean_q_dot_n=' + str(round(cold_q_dot_n, 6)), flush=True)\n"
        "print('hot_mean_q_dot_n=' + str(round(hot_q_dot_n, 6)), flush=True)\n"
        "\n"
            "# Analytical heat rate\n"
            "Q_analytical = 25.0\n"
            "tolerance = 0.15 * Q_analytical\n"
        "\n"
        "# Assertions\n"
        "assert cold_hr < 0, 'cold heat rate should be negative, got ' + str(cold_hr)\n"
        "assert hot_hr > 0, 'hot heat rate should be positive, got ' + str(hot_hr)\n"
        "assert abs(cold_mag - Q_analytical) <= tolerance, \\\n"
        "    'cold magnitude ' + str(cold_mag) + ' W not within ' + str(tolerance) + ' W of ' + str(Q_analytical) + ' W'\n"
        "assert abs(hot_mag - Q_analytical) <= tolerance, \\\n"
        "    'hot magnitude ' + str(hot_mag) + ' W not within ' + str(tolerance) + ' W of ' + str(Q_analytical) + ' W'\n"
        "assert imbalance <= 0.05, 'energy imbalance ' + str(imbalance) + ' > 5%'\n"
        "print('{_MARKER}')\n"
    )

    code = (
        "import sys; sys.path.insert(0, {_src!r})\n".format(_src=_SRC)
        + body.format(_ws=workspace, _MARKER=_MARKER)
    )

    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=300, check=False,
    )

    # Print output for debugging
    if proc.stdout:
        print("STDOUT:", proc.stdout)
    if proc.stderr:
        print("STDERR:", proc.stderr)

    assert proc.returncode == 0 and _MARKER in proc.stdout, (
        proc.stdout + proc.stderr
    )