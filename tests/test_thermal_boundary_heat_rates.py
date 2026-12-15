"""SPR-based thermal boundary heat-rate tests.

Covers the Superconvergent Patch Recovery (SPR) boundary heat-rate helpers in
``freecad_bridge.runner``:

* local least-squares polynomial patch recovery from nodal NTEMP (never FRD
  FLUX),
* tetrahedral-connectivity patch building with mesh-scaled adaptive radius
  expansion,
* quadratic/linear fallback with explicit rank-deficiency rejection,
* boundary integration over mapped type-9 triangles with the 4-point triangle
  rule and BREP orientation-aware outward normals,
* the Q_entering = -∫ q·n_outward dA sign convention.

Pure-Python unit tests run without FreeCAD.  Real CalculiX slab benchmarks are
gated on ``requires_freecad`` and skipped when no FreeCAD console is available.
"""

from __future__ import annotations

import inspect
import json
import math
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import FreeCadBridge, find_freecad_executable
from freecad_mcp.freecad_bridge.runner import (
    _thermal_compute_boundary_heat_rates,
    _thermal_spr_boundary_heat_rate,
    _thermal_spr_least_squares_qr,
    _thermal_spr_recover_gradient,
    _thermal_brep_face_outward_normal,
    _thermal_tet_face_adjacency,
    _thermal_tet_node_adjacency,
    _thermal_spr_seed_h_local,
    _thermal_spr_local_patch,
)
from freecad_mcp.freecad_bridge import runner as _runner

_DISCOVERED = find_freecad_executable()


def _discover_solver_tool(stem: str):
    """Locate a solver executable (e.g. ``ccx``/``gmsh``).

    Mirrors the established ``_fem_find_ccx``/``_fem_find_gmsh`` behavior
    (PATH first, then beside the FreeCAD console executable, which is where
    the FreeCAD installation ships ``ccx.exe``/``gmsh.exe``) without
    hardcoding any machine-specific installation path.  Returns the path as
    a string, or ``None`` when the tool genuinely cannot be discovered.
    """
    found = shutil.which(stem) or shutil.which(stem + ".exe")
    if found:
        return found
    if _DISCOVERED is not None:
        bindir = Path(_DISCOVERED).parent
        for name in (stem + ".exe", stem):
            candidate = bindir / name
            if candidate.is_file():
                return str(candidate)
    return None


_CCX = _discover_solver_tool("ccx")
_GMSH = _discover_solver_tool("gmsh")
_SRC = str(Path(__file__).resolve().parent.parent / "src")

requires_freecad = pytest.mark.skipif(
    _DISCOVERED is None,
    reason="FreeCAD console executable not found (install FreeCAD or set FREECAD_MCP_FREECAD_EXECUTABLE).",
)
_MISSING_SOLVERS = [
    name
    for name, path in (("ccx (CalculiX)", _CCX), ("gmsh", _GMSH))
    if path is None
]
requires_solvers = pytest.mark.skipif(
    _MISSING_SOLVERS,
    reason=(
        "solver executable(s) not discovered: "
        + ", ".join(_MISSING_SOLVERS)
        + "; searched PATH and the directory of the discovered FreeCAD "
        "executable "
        + (str(_DISCOVERED) if _DISCOVERED is not None else "(none discovered)")
        + "; real benchmarks cannot run."
    ),
)

_MARKER = "THERMAL_BOUNDARY_HEAT_RATES_OK"

Q_ANALYTICAL = 25.0  # 1D slab: k=0.05, A=100, dT=50, L=10 -> 25 W


# ---------------------------------------------------------------------------
# Pure-Python SPR helpers / fixtures
# ---------------------------------------------------------------------------

_CLOUD_OFFSETS = [
    (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0),
    (0.0, 1.0, 0.0), (0.0, -1.0, 0.0),
    (0.0, 0.0, 1.0), (0.0, 0.0, -1.0),
    (0.7, 0.7, 0.0), (0.7, -0.7, 0.0), (-0.7, 0.7, 0.0), (-0.7, -0.7, 0.0),
    (0.7, 0.0, 0.7), (0.7, 0.0, -0.7), (-0.7, 0.0, 0.7), (-0.7, 0.0, -0.7),
    (0.0, 0.7, 0.7), (0.0, 0.7, -0.7), (0.0, -0.7, 0.7), (0.0, -0.7, -0.7),
    (0.5, 0.5, 0.5), (-0.5, -0.5, -0.5), (0.5, -0.5, -0.5), (-0.5, 0.5, 0.5),
]


def _make_cloud(center, scale=1.0):
    """Deterministic cloud of nodes around ``center`` plus tetrahedra.

    Node 0 is at ``center``; every tet uses node 0 as a corner so every tet is
    seeded when the evaluation point is ``center``.  Returns
    (nodes, tetrahedra).  The tet node union has 22 nodes -> supports
    quadratic fits (minimum quadratic support is 20).
    """
    nodes = {0: (float(center[0]), float(center[1]), float(center[2]))}
    for i, off in enumerate(_CLOUD_OFFSETS, start=1):
        nodes[i] = (
            center[0] + off[0] * scale,
            center[1] + off[1] * scale,
            center[2] + off[2] * scale,
        )
    tetrahedra = []
    others = list(range(1, len(_CLOUD_OFFSETS) + 1))
    tag = 1
    for gi in range(0, len(others), 3):
        group = others[gi:gi + 3]
        if len(group) < 3:
            break
        tetrahedra.append({"tag": tag, "nodes": [0, group[0], group[1], group[2]]})
        tag += 1
    return nodes, tetrahedra


def _tets_by_tag(tetrahedra):
    return {t["tag"]: t for t in tetrahedra}


def _seed_tags_for_point(point, nodes, tets):
    """Deterministic test seed: tets incident to the node nearest ``point``
    (non-finite distances sort last; ties break on the smallest node ID)."""
    best_nid = None
    best_key = None
    for nid in sorted(nodes):
        dist = math.dist(point, nodes[nid])
        if not math.isfinite(dist):
            dist = math.inf
        key = (dist, nid)
        if best_key is None or key < best_key:
            best_key = key
            best_nid = nid
    return sorted(t["tag"] for t in tets if best_nid in t["nodes"][:4])


def _recover(point, nodes, tets, temperatures, seed_tags=None, **kwargs):
    if seed_tags is None:
        seed_tags = _seed_tags_for_point(point, nodes, tets)
    return _thermal_spr_recover_gradient(
        point, nodes, tets, temperatures, seed_tags,
        _thermal_tet_face_adjacency(tets),
        _thermal_tet_node_adjacency(tets),
        **kwargs,
    )


def _field_linear(x, y, z):
    return 100.0 + 10.0 * x + 20.0 * y + 30.0 * z


def _grad_linear():
    return (10.0, 20.0, 30.0)


def _field_quad(x, y, z):
    return x * x + y * y + z * z


def _grad_quad(x, y, z):
    return (2.0 * x, 2.0 * y, 2.0 * z)


def _field_quad_indep(x, y, z):
    """Independent quadratic: x^2 + 2 y^2 - z^2 + x y - 0.5 y z + 3 x - y + 2 z + 7."""
    return (
        x * x + 2.0 * y * y - z * z + x * y - 0.5 * y * z
        + 3.0 * x - y + 2.0 * z + 7.0
    )


def _grad_quad_indep(x, y, z):
    return (
        2.0 * x + y + 3.0,
        4.0 * y + x - 0.5 * z - 1.0,
        -2.0 * z - 0.5 * y + 2.0,
    )


def _triangle(elem_tag, nrefs):
    return (elem_tag, list(nrefs))


def _flat_triangle_at_x(xval, yspan=10.0, zspan=10.0, elem_tag=1, start_id=1):
    """Right triangle in the plane x=xval: (x,0,0),(x,yspan,0),(x,0,zspan)."""
    return _triangle(
        elem_tag,
        [start_id, start_id + 1, start_id + 2, start_id + 1, start_id + 2, start_id + 1],
    )


def _make_kuhn_mesh(xs, ys, zs):
    """Structured Kuhn (Freudenthal) tetrahedral mesh on a tensor grid.

    ``xs``/``ys``/``zs`` are the sorted node coordinates along each axis
    (nonuniform lists give a graded mesh).  Each grid cell is split into
    the six Kuhn tets.  Returns (nodes, tetrahedra) with sequential IDs.
    """
    import itertools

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
    return nodes, tets


def _face_ids_on_plane(nodes, tets, axis, value):
    """Sorted corner IDs of the first (lowest-tag) tet face lying in the
    plane ``coord[axis] == value``."""
    for tet in sorted(tets, key=lambda t: t["tag"]):
        face = sorted(
            nid for nid in tet["nodes"][:4]
            if abs(nodes[nid][axis] - value) < 1e-12
        )
        if len(face) == 3:
            return face
    raise AssertionError("no tet face found on plane")


def _tri_area_from_nodes(nodes, ids):
    a, b, c = (nodes[i] for i in ids)
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    cx = uy * vz - uz * vy
    cy = uz * vx - ux * vz
    cz = ux * vy - uy * vx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def _slab_fixture(cells=2, spacing=5.0):
    """Kuhn mesh of [0, cells*spacing]^3 plus cold (x=0) / hot (x=max)
    boundary-face corner ID triples taken from actual tet faces."""
    coords = [spacing * i for i in range(cells + 1)]
    nodes, tets = _make_kuhn_mesh(coords, coords, coords)
    cold_ids = _face_ids_on_plane(nodes, tets, 0, 0.0)
    hot_ids = _face_ids_on_plane(nodes, tets, 0, cells * spacing)
    return nodes, tets, cold_ids, hot_ids


# ---------------------------------------------------------------------------
# 1. Exact recovery of constant and linear temperature fields
# ---------------------------------------------------------------------------

def test_spr_constant_field_zero_gradient():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: 50.0 for nid, coord in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    assert rec["degree"] in (1, 2)
    gx, gy, gz = rec["gradient"]
    assert abs(gx) < 1e-9 and abs(gy) < 1e-9 and abs(gz) < 1e-9
    assert "failed_patches" not in rec
    assert rec["condition"] < 1e12


def test_spr_linear_field_exact_gradient():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_linear()
    assert abs(gx - ex) < 1e-9, gx
    assert abs(gy - ey) < 1e-9, gy
    assert abs(gz - ez) < 1e-9, gz


def test_spr_linear_field_offset_center():
    center = (1.5, -2.0, 3.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_linear()
    assert abs(gx - ex) < 1e-9
    assert abs(gy - ey) < 1e-9
    assert abs(gz - ez) < 1e-9


# ---------------------------------------------------------------------------
# 2. Quadratic field recovery
# ---------------------------------------------------------------------------

def test_spr_quadratic_field_exact_at_origin():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_quad(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_quad(0.0, 0.0, 0.0)
    assert abs(gx - ex) < 1e-9
    assert abs(gy - ey) < 1e-9
    assert abs(gz - ez) < 1e-9


def test_spr_quadratic_field_exact_at_offset():
    center = (0.3, -0.2, 0.5)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_quad(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_quad(0.3, -0.2, 0.5)
    assert abs(gx - ex) < 1e-9
    assert abs(gy - ey) < 1e-9
    assert abs(gz - ez) < 1e-9


def test_spr_independent_quadratic_field():
    center = (-0.4, 1.1, 0.7)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_quad_indep(-0.4, 1.1, 0.7)
    assert abs(gx - ex) < 1e-8
    assert abs(gy - ey) < 1e-8
    assert abs(gz - ez) < 1e-8


# ---------------------------------------------------------------------------
# 3. Rotated and asymmetric tetrahedral geometry
# ---------------------------------------------------------------------------

def test_spr_rotated_tet_geometry():
    """Evaluation point at the centroid of a rotated, asymmetric tet cloud."""
    corners = [(0.3, -0.2, 0.5), (1.7, 0.4, -0.3), (-0.4, 1.5, 0.8), (0.9, -0.6, 2.1)]
    center = tuple(sum(c[q] for c in corners) / 4.0 for q in range(3))
    nodes, tets = _make_cloud(center, scale=0.8)
    temperatures = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures)
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_quad_indep(*center)
    assert abs(gx - ex) < 1e-7
    assert abs(gy - ey) < 1e-7
    assert abs(gz - ez) < 1e-7


# ---------------------------------------------------------------------------
# 4. Patch radius expansion and linear fallback
# ---------------------------------------------------------------------------

def test_spr_layer_expansion_via_node_fallback_reaches_quadratic():
    """Seeded with one cloud tet, face growth stalls (cloud tets share only
    node 0) and node-adjacency fallback expands to the full cloud."""
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    rec = _recover(center, nodes, tets, temperatures, seed_tags=[1])
    assert rec["degree"] == 2
    assert rec["node_fallback_used"] is True
    assert rec["layer"] >= 1
    assert rec["expansions"] >= 1
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_quad_indep(*center)
    assert abs(gx - ex) < 1e-8
    assert abs(gy - ey) < 1e-8
    assert abs(gz - ez) < 1e-8


def test_spr_linear_fallback_when_quadratic_rank_deficient():
    """All patch nodes lie on a sphere: x^2+y^2+z^2=1 makes the quadratic
    design rank deficient, while the linear design remains full rank."""
    axis_points = [
        (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0),
        (0.0, -1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0),
    ]
    s = 1.0 / math.sqrt(3.0)
    corner_points = [
        (sx * s, sy * s, sz * s)
        for sx in (1.0, -1.0) for sy in (1.0, -1.0) for sz in (1.0, -1.0)
    ]
    third_points = []
    for template in ((2.0 / 3.0, 2.0 / 3.0, 1.0 / 3.0),
                     (2.0 / 3.0, 1.0 / 3.0, 2.0 / 3.0),
                     (1.0 / 3.0, 2.0 / 3.0, 2.0 / 3.0)):
        for sx in (1.0, -1.0):
            for sy in (1.0, -1.0):
                for sz in (1.0, -1.0):
                    third_points.append(
                        (sx * template[0], sy * template[1], sz * template[2]))
    points = axis_points + corner_points + third_points
    nodes = {i + 1: p for i, p in enumerate(points)}
    # Fan tets from node 1 (1,0,0) over disjoint triples of the other nodes.
    tets = []
    tag = 1
    rest = list(range(2, len(points) + 1))
    for gi in range(0, len(rest) - 2, 3):
        tets.append({"tag": tag, "nodes": [1, rest[gi], rest[gi + 1], rest[gi + 2]]})
        tag += 1
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    rec = _recover((0.0, 0.0, 0.0), nodes, tets, temperatures)
    assert rec["degree"] == 1
    assert rec["linear_fallback_count"] == 1
    assert rec["condition"] <= 1e3
    gx, gy, gz = rec["gradient"]
    ex, ey, ez = _grad_linear()
    assert abs(gx - ex) < 1e-8
    assert abs(gy - ey) < 1e-8
    assert abs(gz - ez) < 1e-8


# ---------------------------------------------------------------------------
# 5. Rank-deficient / underdetermined patch rejection
# ---------------------------------------------------------------------------

def test_spr_underdetermined_patch_rejected():
    """A single tet (4 patch nodes) is below the linear minimum of 8 nodes."""
    nodes = {
        0: (0.0, 0.0, 0.0), 1: (1.0, 0.0, 0.0),
        2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0),
    }
    tets = [{"tag": 1, "nodes": [0, 1, 2, 3]}]
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    with pytest.raises(ValueError, match="spr_patch_fit_failed.*insufficient_support"):
        _recover((0.0, 0.0, 0.0), nodes, tets, temperatures)


def test_spr_collinear_patch_rejected():
    """Collinear nodes make the quadratic design matrix rank deficient."""
    center = (0.0, 0.0, 0.0)
    nodes = {0: (0.0, 0.0, 0.0)}
    for i in range(1, 10):
        nodes[i] = (float(i), 0.0, 0.0)  # all collinear on x-axis
    tets = [{"tag": 1, "nodes": [0, 1, 2, 3]}]
    temperatures = {nid: _field_quad(*c) for nid, c in nodes.items()}
    # Collinear patch cannot support a quadratic (rank deficient) and may not
    # even support linear well; expect an explicit failure rather than a silent
    # wrong gradient.
    with pytest.raises(ValueError):
        _recover(center, nodes, tets, temperatures)


# ---------------------------------------------------------------------------
# 6. Non-finite rejection
# ---------------------------------------------------------------------------

def test_spr_non_finite_coordinates_rejected():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    bad = dict(nodes)
    bad[1] = (float("nan"), 0.0, 0.0)
    temperatures = {nid: _field_linear(*c) for nid, c in bad.items() if math.isfinite(c[0])}
    temperatures[1] = float("nan")
    with pytest.raises(ValueError, match="non_finite_coordinates|non_finite_node_coordinates|non_finite_point|spr_patch_fit_failed"):
        _recover(center, bad, tets, temperatures)


def test_spr_non_finite_temperature_rejected():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    temperatures[5] = float("inf")
    with pytest.raises(ValueError, match="spr_patch_fit_failed.*missing_or_nonfinite_temperature"):
        _recover(center, nodes, tets, temperatures)


def test_spr_non_finite_point_rejected():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    with pytest.raises(ValueError, match="non_finite_point|invalid_point"):
        _recover((float("nan"), 0.0, 0.0), nodes, tets, temperatures)


# ---------------------------------------------------------------------------
# 7. Actual node-ID mapping and missing-node errors
# ---------------------------------------------------------------------------

def test_spr_boundary_missing_node_in_mesh():
    """A boundary triangle referencing a node absent from the mesh is an error."""
    nodes = {0: (0.0, 0.0, 0.0), 1: (0.0, 1.0, 0.0), 2: (0.0, 0.0, 1.0)}
    tets = [{"tag": 1, "nodes": [0, 1, 2, 0]}]
    temperatures = {0: 100.0, 1: 110.0, 2: 130.0}
    triangles = [_triangle(1, [0, 1, 99, 1, 99, 1])]  # node 99 missing
    with pytest.raises(ValueError, match="missing_boundary_node"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, triangles, 0.05, (-1.0, 0.0, 0.0), 50.0
        )


def test_spr_boundary_missing_temperature_node():
    """Patch node missing from the temperature field propagates as failure."""
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_linear(*c) for nid, c in nodes.items()}
    del temperatures[7]  # node 7 is in the cloud/patch
    triangles = [_flat_triangle_at_x(0.0)]
    with pytest.raises(ValueError, match="spr_patch_fit_failed.*missing_or_nonfinite_temperature"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, triangles, 0.05, (-1.0, 0.0, 0.0), 50.0,
        )


# ---------------------------------------------------------------------------
# 8. Correct boundary normals and heat-rate signs
# ---------------------------------------------------------------------------

def test_spr_cold_hot_signs_and_magnitudes():
    """Linear slab: cold face negative, hot face positive, equal magnitudes.

    T = 100 + 10*x, k = 0.05.  grad = (10, 0, 0), q = (-0.5, 0, 0).
    Cold face at x=0, n=(-1,0,0): q·n = +0.5 -> Q_entering = -0.5*A.
    Hot face at x=10, n=(1,0,0): q·n = -0.5 -> Q_entering = +0.5*A.
    Each boundary triangle is a tet face with legs 5 -> A = 12.5 -> |Q| = 6.25.
    """
    k = 0.05
    nodes, tets, cold_ids, hot_ids = _slab_fixture(cells=2, spacing=5.0)
    temperatures = {nid: 100.0 + 10.0 * c[0] for nid, c in nodes.items()}
    cold_tri = _triangle(1, cold_ids + cold_ids)
    hot_tri = _triangle(2, hot_ids + hot_ids)
    cold_area = _tri_area_from_nodes(nodes, cold_ids)
    hot_area = _tri_area_from_nodes(nodes, hot_ids)
    assert cold_area == pytest.approx(12.5)
    assert hot_area == pytest.approx(12.5)
    result = _thermal_compute_boundary_heat_rates(
        nodes, tets, temperatures, k,
        [cold_tri], [hot_tri],
        (-1.0, 0.0, 0.0), (1.0, 0.0, 0.0),
        cold_area, hot_area,
    )
    assert result["cold_heat_rate"] < 0.0
    assert result["hot_heat_rate"] > 0.0
    assert abs(result["cold_heat_rate_magnitude"] - 0.5 * cold_area) < 1e-6
    assert abs(result["hot_heat_rate_magnitude"] - 0.5 * hot_area) < 1e-6
    assert result["energy_imbalance"] < 1e-9
    assert "cold_failed_patches" not in result
    assert "hot_failed_patches" not in result
    assert "failed_patches" not in result["cold_patch_stats"]
    assert "failed_patches" not in result["hot_patch_stats"]


def test_spr_reversed_normal_flips_sign():
    nodes, tets, cold_ids, hot_ids = _slab_fixture(cells=2, spacing=5.0)
    temperatures = {nid: 100.0 + 10.0 * c[0] for nid, c in nodes.items()}
    cold_tri = _triangle(1, cold_ids + cold_ids)
    hot_tri = _triangle(2, hot_ids + hot_ids)
    # Flip both normals: signs should flip.
    result = _thermal_compute_boundary_heat_rates(
        nodes, tets, temperatures, 0.05,
        [cold_tri], [hot_tri],
        (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0),
        _tri_area_from_nodes(nodes, cold_ids),
        _tri_area_from_nodes(nodes, hot_ids),
    )
    assert result["cold_heat_rate"] > 0.0
    assert result["hot_heat_rate"] < 0.0


# ---------------------------------------------------------------------------
# 9. Triangle quadrature exactness
# ---------------------------------------------------------------------------

def test_spr_triangle_quadrature_constant_integrand_exact():
    """Integrating q·n = constant over a triangle must equal constant*area."""
    # Constant gradient field -> constant q·n.  Use linear field so SPR recovers
    # the exact constant gradient at every quadrature point.
    nodes, tets, cold_ids, _hot_ids = _slab_fixture(cells=2, spacing=5.0)
    temperatures = {nid: 100.0 + 10.0 * c[0] for nid, c in nodes.items()}
    # Single cold triangle at x=0, normal (-1,0,0). q·n = +0.5 constant.
    # Q_entering = -0.5 * area exactly.
    tri = _triangle(1, cold_ids + cold_ids)
    tri_area = _tri_area_from_nodes(nodes, cold_ids)
    result = _thermal_spr_boundary_heat_rate(
        nodes, tets, temperatures, [tri], 0.05, (-1.0, 0.0, 0.0), tri_area,
    )
    assert abs(result["heat_rate"] - (-0.5 * tri_area)) < 1e-9
    assert abs(result["mesh_area"] - tri_area) < 1e-9
    assert result["integration_points"] == 4


# ---------------------------------------------------------------------------
# 10. Determinism and reordering
# ---------------------------------------------------------------------------

def test_spr_deterministic_repeat():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    r1 = _recover(center, nodes, tets, temperatures)
    r2 = _recover(center, nodes, tets, temperatures)
    assert r1["gradient"] == r2["gradient"]
    assert r1["degree"] == r2["degree"]
    assert r1["node_count"] == r2["node_count"]


def test_spr_reordered_nodes_elements_same_result():
    center = (0.0, 0.0, 0.0)
    nodes, tets = _make_cloud(center, scale=1.0)
    temperatures = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    base = _recover(center, nodes, tets, temperatures)
    # Reorder node dict keys and tet list order.
    reordered_nodes = {nid: nodes[nid] for nid in sorted(nodes, reverse=True)}
    reordered_tets = list(reversed(tets))
    reordered_temps = {nid: temperatures[nid] for nid in sorted(temperatures, reverse=True)}
    redone = _recover(center, reordered_nodes, reordered_tets, reordered_temps)
    assert base["gradient"] == redone["gradient"]
    assert base["degree"] == redone["degree"]
    assert base["node_count"] == redone["node_count"]


# ---------------------------------------------------------------------------
# 11. Sliver boundary element with well-supported surrounding patch
# ---------------------------------------------------------------------------

def test_spr_sliver_boundary_element():
    """A sliver (tiny-area) boundary triangle still recovers a good gradient."""
    nodes, tets, cold_ids, _hot_ids = _slab_fixture(cells=2, spacing=5.0)
    temps = {nid: 100.0 + 10.0 * c[0] for nid, c in nodes.items()}
    a, b = cold_ids[0], cold_ids[1]
    ca, cb = nodes[a], nodes[b]
    # Sliver apex: edge midpoint displaced 1e-3 in z (tiny area, seed fallback
    # uses tetrahedra incident to the two shared corners a and b).
    sliver_id = max(nodes) + 1
    nodes = dict(nodes)
    nodes[sliver_id] = (
        0.0,
        0.5 * (ca[1] + cb[1]),
        0.5 * (ca[2] + cb[2]) + 1e-3,
    )
    temps[sliver_id] = 100.0
    sliver = _triangle(1, [a, b, sliver_id, a, b, sliver_id])
    sliver_area = _tri_area_from_nodes(nodes, [a, b, sliver_id])
    assert sliver_area == pytest.approx(0.0025)
    result = _thermal_spr_boundary_heat_rate(
        nodes, tets, temps, [sliver], 0.05,
        (-1.0, 0.0, 0.0), sliver_area,
    )
    assert "failed_patches" not in result
    assert "failed_patches" not in result["patch_stats"]
    # Linear field: Q_entering = -0.5 * area exactly, sign negative.
    assert result["heat_rate"] == pytest.approx(-0.5 * sliver_area, abs=1e-12)


# ---------------------------------------------------------------------------
# 12. Cold/hot face overlap and invalid topology rejection
# ---------------------------------------------------------------------------

def test_spr_cold_hot_overlap_rejected():
    nodes = {
        1: (0.0, 0.0, 0.0), 2: (0.0, 10.0, 0.0), 3: (0.0, 0.0, 10.0),
        4: (10.0, 0.0, 0.0), 5: (10.0, 10.0, 0.0), 6: (10.0, 0.0, 10.0),
    }
    tets = [
        {"tag": 1, "nodes": [1, 2, 3, 4]},
        {"tag": 2, "nodes": [4, 5, 6, 1]},
    ]
    temperatures = {nid: 100.0 + 10.0 * c[0] for nid, c in nodes.items()}
    same_tri = _flat_triangle_at_x(0.0, elem_tag=1, start_id=1)
    with pytest.raises(ValueError, match="overlapping_cold_hot_node_sets|spr_patch_fit_failed|missing_boundary_node"):
        _thermal_compute_boundary_heat_rates(
            nodes, tets, temperatures, 0.05,
            [same_tri], [same_tri],
            (-1.0, 0.0, 0.0), (1.0, 0.0, 0.0),
            50.0, 50.0,
        )


def test_spr_invalid_normal_rejected():
    nodes = {1: (0.0, 0.0, 0.0), 2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0)}
    tets = [{"tag": 1, "nodes": [1, 2, 3, 1]}]
    temperatures = {1: 100.0, 2: 110.0, 3: 130.0}
    tri = _triangle(1, [1, 2, 3, 1, 2, 3])
    with pytest.raises(ValueError, match="non_unit_normal|invalid_normal"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, [tri], 0.05, (2.0, 0.0, 0.0), 1.0,
        )
    with pytest.raises(ValueError, match="non_unit_normal|invalid_normal"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, [tri], 0.05, (0.0, 0.0, 0.0), 1.0,
        )


def test_spr_invalid_area_rejected():
    nodes = {1: (0.0, 0.0, 0.0), 2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0)}
    tets = [{"tag": 1, "nodes": [1, 2, 3, 1]}]
    temperatures = {1: 100.0, 2: 110.0, 3: 130.0}
    tri = _triangle(1, [1, 2, 3, 1, 2, 3])
    with pytest.raises(ValueError, match="invalid_area"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, [tri], 0.05, (1.0, 0.0, 0.0), 0.0,
        )
    with pytest.raises(ValueError, match="invalid_area"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, [tri], 0.05, (1.0, 0.0, 0.0), -1.0,
        )


def test_spr_empty_boundary_triangles_rejected():
    nodes = {1: (0.0, 0.0, 0.0), 2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0)}
    tets = [{"tag": 1, "nodes": [1, 2, 3, 1]}]
    temperatures = {1: 100.0, 2: 110.0, 3: 130.0}
    with pytest.raises(ValueError, match="empty_boundary_triangles"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, [], 0.05, (1.0, 0.0, 0.0), 1.0,
        )


def test_spr_degenerate_triangle_rejected():
    nodes = {1: (0.0, 0.0, 0.0), 2: (0.0, 0.0, 0.0), 3: (0.0, 0.0, 0.0)}
    tets = [{"tag": 1, "nodes": [1, 2, 3, 1]}]
    temperatures = {1: 100.0, 2: 110.0, 3: 130.0}
    tri = _triangle(1, [1, 2, 3, 1, 2, 3])
    with pytest.raises(ValueError, match="degenerate_boundary_triangle"):
        _thermal_spr_boundary_heat_rate(
            nodes, tets, temperatures, [tri], 0.05, (1.0, 0.0, 0.0), 1.0,
        )


# ---------------------------------------------------------------------------
# Outward normal respects Face.Orientation (no FreeCAD)
# ---------------------------------------------------------------------------

class _Vec:
    __slots__ = ("x", "y", "z")

    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z


class _MockFace:
    __slots__ = ("orientation", "axis", "normal")

    def __init__(self, orientation, axis, normal):
        self.orientation = orientation
        self.axis = axis
        self.normal = normal

    @property
    def Orientation(self):
        return self.orientation

    @property
    def ParameterRange(self):
        return (0.0, 1.0, 0.0, 1.0)

    def valueAt(self, u, v):
        return _Vec(u, v, 0.0)

    def isInside(self, pt, tol, strict):
        return True

    def normalAt(self, u, v):
        return _Vec(self.normal.x, self.normal.y, self.normal.z)


def test_brep_face_outward_normal_uses_orientation_aware_normalAt():
    forward = _MockFace("Forward", _Vec(1.0, 0.0, 0.0), _Vec(1.0, 0.0, 0.0))
    reversed_face = _MockFace("Reversed", _Vec(1.0, 0.0, 0.0), _Vec(-1.0, 0.0, 0.0))
    assert _thermal_brep_face_outward_normal(forward) == (1.0, 0.0, 0.0)
    assert _thermal_brep_face_outward_normal(reversed_face) == (-1.0, 0.0, 0.0)


def test_brep_face_outward_normal_invalid_face():
    with pytest.raises(ValueError, match="invalid_face"):
        _thermal_brep_face_outward_normal(None)


# ---------------------------------------------------------------------------
# Step 1: tetrahedral adjacency + bounded local patch builder (synthetic)
# ---------------------------------------------------------------------------


def _adj_tet(tag, nodes):
    return {"tag": tag, "nodes": list(nodes)}


def _chain_tets(count):
    """Face-sharing chain: each new tet shares one face with the previous
    and adds exactly one new node ID."""
    tets = [_adj_tet(1, [0, 1, 2, 3])]
    shared = (0, 1, 2)
    next_id = 4
    for tag in range(2, count + 1):
        tets.append(_adj_tet(tag, [shared[0], shared[1], shared[2], next_id]))
        shared = (0, 1, next_id)
        next_id += 1
    return tets


def _line_coords(count, scale=1.0):
    return {i: (i * scale, 0.0, 0.0) for i in range(count + 10)}


def _local_patch(tets, nodes, seeds=(1,), point=(0.0, 0.0, 0.0),
                 h_local=100.0, **kwargs):
    return _thermal_spr_local_patch(
        tets, nodes, list(seeds),
        _thermal_tet_face_adjacency(tets),
        _thermal_tet_node_adjacency(tets),
        point, h_local, **kwargs,
    )


def test_face_adjacency_shared_face():
    tets = [_adj_tet(1, [0, 1, 2, 3]), _adj_tet(2, [0, 1, 2, 4])]
    assert _thermal_tet_face_adjacency(tets) == {1: [2], 2: [1]}


def test_face_adjacency_edge_only_sharing_is_not_face_adjacent():
    tets = [_adj_tet(1, [0, 1, 2, 3]), _adj_tet(2, [0, 1, 4, 5])]
    assert _thermal_tet_face_adjacency(tets) == {1: [], 2: []}


def test_node_only_sharing_not_face_adjacent_but_node_adjacent():
    tets = [_adj_tet(1, [0, 1, 2, 3]), _adj_tet(2, [0, 4, 5, 6])]
    assert _thermal_tet_face_adjacency(tets) == {1: [], 2: []}
    assert _thermal_tet_node_adjacency(tets) == {1: [2], 2: [1]}


def test_boundary_faces_have_no_adjacency():
    assert _thermal_tet_face_adjacency([_adj_tet(7, [0, 1, 2, 3])]) == {7: []}
    assert _thermal_tet_node_adjacency([_adj_tet(7, [0, 1, 2, 3])]) == {7: []}


def test_non_manifold_face_rejected():
    tets = [
        _adj_tet(1, [0, 1, 2, 3]),
        _adj_tet(2, [0, 1, 2, 4]),
        _adj_tet(3, [0, 1, 2, 5]),
    ]
    with pytest.raises(ValueError, match="non_manifold_face"):
        _thermal_tet_face_adjacency(tets)


def test_adjacency_deterministic_regardless_of_input_order():
    tets = _chain_tets(5)
    reversed_tets = list(reversed(tets))
    assert _thermal_tet_face_adjacency(tets) == _thermal_tet_face_adjacency(reversed_tets)
    assert _thermal_tet_node_adjacency(tets) == _thermal_tet_node_adjacency(reversed_tets)
    for neighbours in _thermal_tet_face_adjacency(tets).values():
        assert neighbours == sorted(neighbours)


def test_adjacency_validation_duplicate_tag_and_bad_corners():
    with pytest.raises(ValueError, match="duplicate_tetrahedron_tag"):
        _thermal_tet_face_adjacency(
            [_adj_tet(1, [0, 1, 2, 3]), _adj_tet(1, [0, 1, 2, 4])])
    with pytest.raises(ValueError, match="degenerate_tetrahedron_corners"):
        _thermal_tet_node_adjacency([_adj_tet(1, [0, 1, 2, 2])])
    with pytest.raises(ValueError, match="invalid_tetrahedron_nodes"):
        _thermal_tet_face_adjacency([_adj_tet(1, [0, 1, 2])])


def test_node_adjacency_uses_corners_only_not_midsides():
    # Tets share only midside node 8 (index >= 4): no node adjacency.
    t1 = _adj_tet(1, [0, 1, 2, 3, 8, 9, 10, 11, 12, 13])
    t2 = _adj_tet(2, [4, 5, 6, 7, 8, 14, 15, 16, 17, 18])
    assert _thermal_tet_node_adjacency([t1, t2]) == {1: [], 2: []}
    assert _thermal_tet_face_adjacency([t1, t2]) == {1: [], 2: []}


def test_seed_h_local_even_median_is_mean_of_middle_pair():
    nodes = {
        0: (0.0, 0.0, 0.0), 1: (1.0, 0.0, 0.0),
        2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0),
    }
    tets = [_adj_tet(1, [0, 1, 2, 3])]
    # Edges: 1, 1, 1, sqrt(2), sqrt(2), sqrt(2) -> median (1+sqrt(2))/2.
    h = _thermal_spr_seed_h_local(tets, nodes, [1])
    assert abs(h - (1.0 + math.sqrt(2.0)) / 2.0) < 1e-12


def test_seed_h_local_degenerate_geometry_rejected():
    nodes = {
        0: (0.0, 0.0, 0.0), 1: (0.0, 0.0, 0.0),
        2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0),
    }
    with pytest.raises(ValueError, match="degenerate_seed_geometry"):
        _thermal_spr_seed_h_local([_adj_tet(1, [0, 1, 2, 3])], nodes, [1])


def test_local_patch_complete_layer_growth_sorted_outputs():
    tets = _chain_tets(4)
    result = _local_patch(
        tets, _line_coords(10, scale=0.1), h_local=100.0,
        min_support_nodes=6,
    )
    assert result["tetrahedron_tags"] == [1, 2, 3]
    assert result["node_ids"] == [0, 1, 2, 3, 4, 5]
    assert result["layer"] == 2
    assert result["stopping_reason"] == "sufficient_support"
    assert result["sufficient_support"] is True
    assert result["node_fallback_used"] is False


def test_local_patch_collects_all_ten_tet_nodes():
    tets = [_adj_tet(1, list(range(10)))]
    result = _local_patch(
        tets, _line_coords(10, scale=0.1), h_local=100.0,
        min_support_nodes=10,
    )
    assert result["node_ids"] == list(range(10))
    assert result["layer"] == 0
    assert result["sufficient_support"] is True


def test_local_patch_node_fallback_when_face_growth_stalls():
    tets = [_adj_tet(1, [0, 1, 2, 3]), _adj_tet(2, [0, 4, 5, 6])]
    result = _local_patch(
        tets, _line_coords(10, scale=0.1), h_local=100.0,
        min_support_nodes=7,
    )
    assert result["tetrahedron_tags"] == [1, 2]
    assert result["node_ids"] == [0, 1, 2, 3, 4, 5, 6]
    assert result["node_fallback_used"] is True
    assert result["stopping_reason"] == "sufficient_support"


def test_local_patch_insufficient_support_reported_not_accepted():
    tets = [_adj_tet(1, [0, 1, 2, 3])]
    result = _local_patch(
        tets, _line_coords(10, scale=0.1), h_local=100.0,
        min_support_nodes=20,
    )
    assert result["tetrahedron_tags"] == [1]
    assert result["sufficient_support"] is False
    assert result["stopping_reason"] == "stalled_growth"


def test_local_patch_max_layer_enforced():
    tets = _chain_tets(8)
    result = _local_patch(
        tets, _line_coords(20, scale=0.1), h_local=100.0,
        min_support_nodes=100,
    )
    assert result["layer"] == 6
    assert result["tetrahedron_tags"] == [1, 2, 3, 4, 5, 6, 7]
    assert result["stopping_reason"] == "layer_cap"
    assert result["sufficient_support"] is False


def test_local_patch_node_cap_stops_before_complete_layer():
    tets = _chain_tets(6)
    result = _local_patch(
        tets, _line_coords(20, scale=0.1), h_local=100.0,
        min_support_nodes=100, max_nodes=6,
    )
    # Seed (4 nodes) + L1 (5) + L2 (6) fit; L3 would reach 7 > 6 and is
    # not added at all -- no partial-layer truncation.
    assert result["tetrahedron_tags"] == [1, 2, 3]
    assert result["node_ids"] == [0, 1, 2, 3, 4, 5]
    assert result["layer"] == 2
    assert result["stopping_reason"] == "node_cap"


def test_local_patch_radius_cap_stops_before_complete_layer():
    tets = _chain_tets(6)
    result = _local_patch(
        tets, _line_coords(20, scale=1.0), h_local=1.0,
        min_support_nodes=100,
    )
    # Radius cap = 4*h_local = 4.  L1 adds node 4 (dist 4, ok); L2 would
    # add node 5 (dist 5 > 4) and is not added.
    assert result["tetrahedron_tags"] == [1, 2]
    assert result["stopping_reason"] == "radius_cap"
    assert result["max_radius"] == 4.0


def test_local_patch_seed_exceeding_hard_cap_fails_explicitly():
    # Seed patch node cap is still enforced
    ten_node_tets = [_adj_tet(1, list(range(10)))]
    with pytest.raises(ValueError, match="seed_patch_exceeds_node_limit"):
        _local_patch(ten_node_tets, _line_coords(10, scale=0.1),
                     h_local=100.0, min_support_nodes=10, max_nodes=5)
    # Seed patch radius cap is no longer enforced at layer 0 (allowing growth to
    # apply the cap on subsequent layers).  Verify that a seed patch exceeding
    # the radius cap is accepted at layer 0, but the first growth layer hits
    # the radius cap and stops at layer 0.
    tets = _chain_tets(2)
    result = _local_patch(tets, _line_coords(10, scale=1.0), h_local=0.5,
                          min_support_nodes=100)
    assert result["layer"] == 0
    assert result["stopping_reason"] == "radius_cap"
    assert result["sufficient_support"] is False


# ---------------------------------------------------------------------------
# Step 2: pivoted-QR least-squares helper (synthetic)
# ---------------------------------------------------------------------------

_QR_POINTS = (
    [(x, y, z) for x in (-1.0, 1.0) for y in (-1.0, 1.0) for z in (-1.0, 1.0)]
    + [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0),
       (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), (0.0, 0.0, 0.0)]
)


def _qr_rows(points, degree):
    rows = []
    for x, y, z in points:
        if degree == 1:
            rows.append([1.0, x, y, z])
        else:
            rows.append([1.0, x, y, z, x * x, y * y, z * z, x * y, y * z, z * x])
    return rows


def _qr_linear_values(points):
    return [5.0 - 2.0 * x + 3.0 * y + 0.5 * z for x, y, z in points]


def test_qr_exact_linear_recovery():
    result = _thermal_spr_least_squares_qr(
        _qr_rows(_QR_POINTS, 1), _qr_linear_values(_QR_POINTS), 1)
    assert result["coefficients"] == pytest.approx(
        [5.0, -2.0, 3.0, 0.5], abs=1e-9)
    assert result["rms_residual"] < 1e-9
    assert result["rank"] == 4
    assert result["n_terms"] == 4
    assert result["n_samples"] == len(_QR_POINTS)
    assert result["degree"] == 1
    assert sorted(result["pivots"]) == [0, 1, 2, 3]
    assert result["condition_ratio"] <= 1e3
    assert result["fitted_values"] == pytest.approx(
        _qr_linear_values(_QR_POINTS), abs=1e-9)


def test_qr_exact_quadratic_recovery():
    values = [
        2.0 - x + 0.5 * y + 3.0 * z + 0.25 * x * x - 0.75 * y * y
        + 1.5 * z * z + 0.3 * x * y - 0.2 * y * z + 0.6 * z * x
        for x, y, z in _QR_POINTS
    ]
    result = _thermal_spr_least_squares_qr(_qr_rows(_QR_POINTS, 2), values, 2)
    assert result["coefficients"] == pytest.approx(
        [2.0, -1.0, 0.5, 3.0, 0.25, -0.75, 1.5, 0.3, -0.2, 0.6], abs=1e-9)
    assert result["rms_residual"] < 1e-9
    assert result["n_terms"] == 10
    assert result["rank"] == 10
    assert sorted(result["pivots"]) == list(range(10))


def test_qr_constant_field():
    result = _thermal_spr_least_squares_qr(
        _qr_rows(_QR_POINTS, 1), [300.0] * len(_QR_POINTS), 1)
    assert result["coefficients"] == pytest.approx(
        [300.0, 0.0, 0.0, 0.0], abs=1e-9)
    assert result["rms_residual"] < 1e-9
    assert result["temperature_range"] == 0.0
    assert result["near_constant"] is True
    assert result["passes_absolute_criterion"] is True
    assert result["rms_over_range"] == pytest.approx(
        result["rms_residual"] / result["absolute_rms_limit"])


def test_qr_row_order_invariance():
    rows = _qr_rows(_QR_POINTS, 1)
    values = _qr_linear_values(_QR_POINTS)
    forward = _thermal_spr_least_squares_qr(rows, values, 1)
    reversed_result = _thermal_spr_least_squares_qr(
        list(reversed(rows)), list(reversed(values)), 1)
    assert reversed_result["coefficients"] == pytest.approx(
        forward["coefficients"], abs=1e-9)


def test_qr_column_scaling_and_pivot_permutation():
    rows = _qr_rows(_QR_POINTS, 1)
    scaled = [[row[0], row[1] * 1e6, row[2], row[3]] for row in rows]
    result = _thermal_spr_least_squares_qr(
        scaled, _qr_linear_values(_QR_POINTS), 1)
    assert sorted(result["pivots"]) == [0, 1, 2, 3]
    assert result["coefficients"] == pytest.approx(
        [5.0, -2.0 * 1e-6, 3.0, 0.5], abs=1e-9)
    assert result["column_scales"][1] == pytest.approx(
        math.hypot(*[row[1] for row in scaled]), rel=1e-12)


def test_qr_duplicate_columns_rank_deficient():
    rows = [[row[0], row[1], row[2], row[1]] for row in _qr_rows(_QR_POINTS, 1)]
    with pytest.raises(ValueError, match="rank_deficient_design"):
        _thermal_spr_least_squares_qr(rows, _qr_linear_values(_QR_POINTS), 1)


def test_qr_coplanar_constant_z_rank_deficient():
    rows = [[1.0, x, y, 0.5] for x, y, _z in _QR_POINTS]
    with pytest.raises(ValueError, match="rank_deficient_design"):
        _thermal_spr_least_squares_qr(rows, _qr_linear_values(_QR_POINTS), 1)


def test_qr_near_dependent_rejected_over_default_limit():
    rows = []
    for i, (x, y, _z) in enumerate(_QR_POINTS):
        rows.append([1.0, x, y, x + 1e-4 * ((i % 3) - 1)])
    values = [1.0 + x + 2.0 * y for x, y, _z in _QR_POINTS]
    with pytest.raises(ValueError, match="ill_conditioned_design"):
        _thermal_spr_least_squares_qr(rows, values, 1)


def test_qr_condition_threshold_is_exact():
    rows = _qr_rows(_QR_POINTS, 1)
    values = _qr_linear_values(_QR_POINTS)
    ratio = _thermal_spr_least_squares_qr(rows, values, 1)["condition_ratio"]
    passed = _thermal_spr_least_squares_qr(rows, values, 1, condition_limit=ratio)
    assert passed["condition_ratio"] == ratio
    with pytest.raises(ValueError, match="ill_conditioned_design"):
        _thermal_spr_least_squares_qr(
            rows, values, 1, condition_limit=math.nextafter(ratio, 0.0))


def _fraction_least_squares(rows, values):
    """Exact normal-equations oracle (tests only) via Fraction arithmetic."""
    n = len(rows[0])
    ata = [[Fraction(0)] * n for _ in range(n)]
    atb = [Fraction(0)] * n
    for row, value in zip(rows, values):
        frow = [Fraction(v) for v in row]
        fvalue = Fraction(value)
        for i in range(n):
            atb[i] += frow[i] * fvalue
            for j in range(n):
                ata[i][j] += frow[i] * frow[j]
    aug = [ata[i] + [atb[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        aug[col], aug[pivot] = aug[pivot], aug[col]
        for r in range(col + 1, n):
            factor = aug[r][col] / aug[col][col]
            for c in range(col, n + 1):
                aug[r][c] -= factor * aug[col][c]
    solution = [Fraction(0)] * n
    for i in range(n - 1, -1, -1):
        acc = aug[i][n] - sum(aug[i][j] * solution[j] for j in range(i + 1, n))
        solution[i] = acc / aug[i][i]
    return [float(v) for v in solution]


def test_qr_noisy_overdetermined_matches_fraction_oracle():
    rows = _qr_rows(_QR_POINTS, 1)
    values = [
        value + 0.01 * ((i * 7) % 5 - 2)
        for i, value in enumerate(_qr_linear_values(_QR_POINTS))
    ]
    result = _thermal_spr_least_squares_qr(rows, values, 1)
    assert result["coefficients"] == pytest.approx(
        _fraction_least_squares(rows, values), abs=1e-9)
    assert result["rms_residual"] > 0.0


def test_qr_near_constant_absolute_criterion():
    values = [300.0 + 1e-7 * x for x, _y, _z in _QR_POINTS]
    result = _thermal_spr_least_squares_qr(_qr_rows(_QR_POINTS, 1), values, 1)
    assert result["temperature_range"] == pytest.approx(2e-7, rel=1e-9)
    assert result["temperature_range"] <= result["absolute_rms_limit"]
    assert result["near_constant"] is True
    assert result["passes_absolute_criterion"] is True
    assert result["coefficients"] == pytest.approx(
        [300.0, 1e-7, 0.0, 0.0], abs=1e-9)


def test_qr_range_normalization_and_residuals():
    rows = _qr_rows(_QR_POINTS, 1)
    values = [
        value + 0.01 * ((i * 7) % 5 - 2)
        for i, value in enumerate(_qr_linear_values(_QR_POINTS))
    ]
    result = _thermal_spr_least_squares_qr(rows, values, 1)
    fitted = [
        math.fsum(row[j] * result["coefficients"][j] for j in range(4))
        for row in rows
    ]
    residuals = [f - v for f, v in zip(fitted, values)]
    value_range = max(values) - min(values)
    rms = math.sqrt(math.fsum(r * r for r in residuals) / len(residuals))
    assert result["fitted_values"] == pytest.approx(fitted, abs=1e-12)
    assert result["residuals"] == pytest.approx(residuals, abs=1e-12)
    assert result["rms_residual"] == pytest.approx(rms, rel=1e-12)
    assert value_range > result["absolute_rms_limit"]
    assert result["rms_over_range"] == pytest.approx(rms / value_range, rel=1e-12)
    assert result["max_over_range"] == pytest.approx(
        max(abs(r) for r in residuals) / value_range, rel=1e-12)


def test_qr_validation_errors():
    rows = _qr_rows(_QR_POINTS, 1)
    values = _qr_linear_values(_QR_POINTS)
    with pytest.raises(ValueError, match="unsupported_degree"):
        _thermal_spr_least_squares_qr(rows, values, 3)
    for bad_limit in (0.0, -1.0, math.inf, math.nan):
        with pytest.raises(ValueError, match="invalid_condition_limit"):
            _thermal_spr_least_squares_qr(rows, values, 1, condition_limit=bad_limit)
    with pytest.raises(ValueError, match="empty_design_matrix"):
        _thermal_spr_least_squares_qr([], [], 1)
    with pytest.raises(ValueError, match="inconsistent_design_shape"):
        _thermal_spr_least_squares_qr(rows, values[:-1], 1)
    ragged = [row[:] for row in rows]
    ragged[0] = ragged[0][:-1]
    with pytest.raises(ValueError, match="ragged_design_matrix"):
        _thermal_spr_least_squares_qr(ragged, values, 1)
    with pytest.raises(ValueError, match="insufficient_samples"):
        _thermal_spr_least_squares_qr(rows[:3], values[:3], 1)
    nan_rows = [row[:] for row in rows]
    nan_rows[0][1] = math.nan
    with pytest.raises(ValueError, match="non_finite_design_matrix"):
        _thermal_spr_least_squares_qr(nan_rows, values, 1)
    inf_rows = [row[:] for row in rows]
    inf_rows[0][1] = math.inf
    with pytest.raises(ValueError, match="non_finite_design_matrix"):
        _thermal_spr_least_squares_qr(inf_rows, values, 1)
    nan_values = values[:]
    nan_values[0] = math.nan
    with pytest.raises(ValueError, match="non_finite_values"):
        _thermal_spr_least_squares_qr(rows, nan_values, 1)
    inf_values = values[:]
    inf_values[0] = math.inf
    with pytest.raises(ValueError, match="non_finite_values"):
        _thermal_spr_least_squares_qr(rows, inf_values, 1)
    zero_column = [[row[0], row[1], row[2], 0.0] for row in rows]
    with pytest.raises(ValueError, match="zero_column_scale"):
        _thermal_spr_least_squares_qr(zero_column, values, 1)


def test_qr_overflowing_values_rejected_as_value_error():
    rows = _qr_rows(_QR_POINTS, 1)
    values = [1e308 if i % 2 == 0 else -1e308 for i in range(len(rows))]
    with pytest.raises(ValueError, match="non_finite"):
        _thermal_spr_least_squares_qr(rows, values, 1)


def test_qr_deterministic_repeat():
    rows = _qr_rows(_QR_POINTS, 2)
    values = _qr_linear_values(_QR_POINTS)
    first = _thermal_spr_least_squares_qr(rows, values, 2)
    second = _thermal_spr_least_squares_qr(rows, values, 2)
    assert first == second


def test_qr_source_forms_no_normal_equations():
    source = inspect.getsource(_thermal_spr_least_squares_qr)
    assert "AtA" not in source
    assert "_thermal_least_squares(" not in source


# ---------------------------------------------------------------------------
# Real CalculiX slab benchmarks (gated on FreeCAD availability)
# ---------------------------------------------------------------------------

def _settings() -> Settings:
    return Settings(freecad_executable=str(_DISCOVERED), freecad_timeout_seconds=180)


def _build_slab_record(tmp_path, mesh_size: float) -> str:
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
         "conductivity": 0.05, "mesh_size": mesh_size},
    )
    assert r_prep.get("success") is True, r_prep.get("error")
    r_mesh = bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
    assert r_mesh.get("success") is True, r_mesh.get("error")
    return workspace


def _run_real_benchmark_body(workspace):
    body = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "import Part\n"
        "from freecad_mcp.freecad_bridge.runner import (\n"
        "    _thermal_assemble_solve_input,\n"
        "    _thermal_execute_solver,\n"
        "    _thermal_parse_frd,\n"
        "    _thermal_brep_face_outward_normal,\n"
        "    _thermal_compute_boundary_heat_rates,\n"
        "    _thermal_map_msh_to_brep_faces,\n"
        "    _thermal_read_msh_nodes_and_type9,\n"
        ")\n"
        "workspace = {_ws!r}\n"
        "fem = Path(workspace) / 'fem' / 'doc'\n"
        "record = json.loads((fem / 'record.json').read_text(encoding='utf-8'))\n"
        "asm = _thermal_assemble_solve_input(record, workspace)\n"
        "sol = _thermal_execute_solver(asm['deck'], str(fem), asm['generation'])\n"
        "assert sol['ok'] is True, sol\n"
        "assert sol['solver'] == 'calculix'\n"
        "assert sol['solver_return_code'] == 0, sol\n"
        "expected_nodes = sorted(asm['mesh']['nodes'].keys())\n"
        "frd_res = _thermal_parse_frd(sol['frd_path'], expected_nodes)\n"
        "temperatures = frd_res['temperatures']\n"
        "nodes = asm['mesh']['nodes']\n"
        "tetrahedra = asm['mesh']['tetrahedra']\n"
        "conductivity = record['conductivity']\n"
        "brep_path = Path(record['brep_path'])\n"
        "shape = Part.read(str(brep_path))\n"
        "cold_selector = record['cold_face']['face_subname']\n"
        "hot_selector = record['hot_face']['face_subname']\n"
        "cold_face_obj = getattr(shape, cold_selector)\n"
        "hot_face_obj = getattr(shape, hot_selector)\n"
        "cold_normal = _thermal_brep_face_outward_normal(cold_face_obj)\n"
        "hot_normal = _thermal_brep_face_outward_normal(hot_face_obj)\n"
        "cold_area = float(cold_face_obj.Area)\n"
        "hot_area = float(hot_face_obj.Area)\n"
        "mapping = _thermal_map_msh_to_brep_faces(asm['msh_path'], str(brep_path), [cold_selector, hot_selector])\n"
        "_nodes, type9_by_entity = _thermal_read_msh_nodes_and_type9(asm['msh_path'])\n"
        "cold_key = mapping[cold_selector]['entity_key']\n"
        "hot_key = mapping[hot_selector]['entity_key']\n"
        "cold_triangles = type9_by_entity[cold_key]\n"
        "hot_triangles = type9_by_entity[hot_key]\n"
        "mesh_nodes = set(asm['mesh']['nodes'].keys())\n"
        "assert set(n for _, nrefs in cold_triangles for n in nrefs) <= mesh_nodes\n"
        "assert set(n for _, nrefs in hot_triangles for n in nrefs) <= mesh_nodes\n"
        "assert not (set(n for _, r in cold_triangles for n in r[:3]) & set(n for _, r in hot_triangles for n in r[:3])), 'cold/hot boundary corner nodes must be disjoint'\n"
        "hr = _thermal_compute_boundary_heat_rates(\n"
        "    nodes, tetrahedra, temperatures, conductivity,\n"
        "    cold_triangles, hot_triangles,\n"
        "    cold_normal, hot_normal, cold_area, hot_area\n"
        ")\n"
        "cold_hr = hr['cold_heat_rate']\n"
        "hot_hr = hr['hot_heat_rate']\n"
        "cold_mag = hr['cold_heat_rate_magnitude']\n"
        "hot_mag = hr['hot_heat_rate_magnitude']\n"
        "imbalance = hr['energy_imbalance']\n"
        "print('cold_heat_rate=' + str(round(cold_hr, 4)) + ' W', flush=True)\n"
        "print('hot_heat_rate=' + str(round(hot_hr, 4)) + ' W', flush=True)\n"
        "print('cold_mag=' + str(round(cold_mag, 4)) + ' W', flush=True)\n"
        "print('hot_mag=' + str(round(hot_mag, 4)) + ' W', flush=True)\n"
        "print('energy_imbalance=' + str(round(imbalance, 6)), flush=True)\n"
        "print('cold_normal=' + str(cold_normal) + ', hot_normal=' + str(hot_normal), flush=True)\n"
        "print('cold_area=' + str(round(cold_area, 1)) + ' mm2', flush=True)\n"
        "print('hot_area=' + str(round(hot_area, 1)) + ' mm2', flush=True)\n"
        "print('cold_pts=' + str(hr['cold_integration_points']) + ', hot_pts=' + str(hr['hot_integration_points']), flush=True)\n"
        "cold_stats = hr['cold_patch_stats']\n"
        "hot_stats = hr['hot_patch_stats']\n"
        "print('cold_degree_mean=' + str(round(cold_stats['degrees']['mean'], 3)), flush=True)\n"
        "print('cold_node_count_mean=' + str(round(cold_stats['node_count']['mean'], 2)), flush=True)\n"
        "print('cold_radius_mean=' + str(round(cold_stats['radius']['mean'], 3)), flush=True)\n"
        "print('cold_condition_mean=' + str(round(cold_stats['condition']['mean'], 3)), flush=True)\n"
        "print('cold_expansions=' + str(cold_stats['expansions']) + ', cold_fallbacks=' + str(cold_stats['fallbacks']), flush=True)\n"
        "print('hot_degree_mean=' + str(round(hot_stats['degrees']['mean'], 3)), flush=True)\n"
        "print('hot_node_count_mean=' + str(round(hot_stats['node_count']['mean'], 2)), flush=True)\n"
        "print('hot_radius_mean=' + str(round(hot_stats['radius']['mean'], 3)), flush=True)\n"
        "print('hot_condition_mean=' + str(round(hot_stats['condition']['mean'], 3)), flush=True)\n"
        "print('hot_expansions=' + str(hot_stats['expansions']) + ', hot_fallbacks=' + str(hot_stats['fallbacks']), flush=True)\n"
        "Q = 25.0\n"
        "tol = 0.05 * Q\n"
        "assert cold_hr < 0, 'cold heat rate should be negative'\n"
        "assert hot_hr > 0, 'hot heat rate should be positive'\n"
        "assert abs(cold_mag - Q) <= tol, 'cold magnitude out of tolerance'\n"
        "assert abs(hot_mag - Q) <= tol, 'hot magnitude out of tolerance'\n"
        "assert imbalance <= 0.05, 'energy imbalance > 5%'\n"
        "print('{_MARKER}')\n"
    )
    return body


@requires_solvers
@requires_freecad
def test_real_calculix_thermal_boundary_heat_rates_04(tmp_path):
    """Real CalculiX slab at mesh_size=0.4 mm; expected 25 W per face."""
    workspace = _build_slab_record(tmp_path, 0.4)
    body = _run_real_benchmark_body(workspace)
    code = (
        "import sys; sys.path.insert(0, {_src!r})\n".format(_src=_SRC)
        + body.format(_ws=workspace, _MARKER=_MARKER)
    )
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=1800, check=False,
    )
    if proc.stdout:
        print("STDOUT:", proc.stdout)
    if proc.stderr:
        print("STDERR:", proc.stderr)
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)


@requires_solvers
@requires_freecad
def test_real_calculix_thermal_boundary_heat_rates_08(tmp_path):
    """Real CalculiX slab at mesh_size=0.8 mm; expected 25 W per face."""
    workspace = _build_slab_record(tmp_path, 0.8)
    body = _run_real_benchmark_body(workspace)
    code = (
        "import sys; sys.path.insert(0, {_src!r})\n".format(_src=_SRC)
        + body.format(_ws=workspace, _MARKER=_MARKER)
    )
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=1800, check=False,
    )
    if proc.stdout:
        print("STDOUT:", proc.stdout)
    if proc.stderr:
        print("STDERR:", proc.stderr)
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)


@requires_solvers
@requires_freecad
def test_real_calculix_rotated_slab_benchmark(tmp_path):
    """Rotated slab benchmark with correct normal/sign handling.

    The slab is rotated 45 degrees about Z so the cold/hot faces are no longer
    axis-aligned; normals come from the BREP (orientation-aware) and signs must
    still be cold<0, hot>0 with ~25 W magnitude.
    """
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run(
        "create_box",
        {"document_id": "doc", "workspace": workspace, "object_name": "B",
         "length": 10, "width": 10, "height": 10},
    )
    # Rotate the body 45 degrees about Z so faces are diagonal in X-Y.
    bridge.run(
        "set_placement",
        {"document_id": "doc", "object_name": "B", "workspace": workspace,
         "x": 0, "y": 0, "z": 0,
         "rotation_axis": [0, 0, 1], "rotation_angle_deg": 45},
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

    body = _run_real_benchmark_body(workspace)
    code = (
        "import sys; sys.path.insert(0, {_src!r})\n".format(_src=_SRC)
        + body.format(_ws=workspace, _MARKER=_MARKER)
    )
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=1800, check=False,
    )
    if proc.stdout:
        print("STDOUT:", proc.stdout)
    if proc.stderr:
        print("STDERR:", proc.stderr)
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)


def _field_cubic_spr(x, y, z):
    return (
        1.0 + 2.0 * x - y + 0.5 * z + 0.3 * x * x - 0.2 * x * y + 0.1 * z * z
        + 0.05 * x ** 3 - 0.03 * y ** 3 + 0.02 * x * y * z
    )


def _grad_cubic_spr(x, y, z):
    return (
        2.0 + 0.6 * x - 0.2 * y + 0.15 * x * x + 0.02 * y * z,
        -1.0 - 0.2 * x + 0.2 * z - 0.09 * y * y + 0.02 * x * z,
        0.5 + 0.2 * z - 0.1 * y + 0.06 * x * y + 0.02 * x * y,
    )


def _rotation_matrix_spr(axis, degrees):
    norm = math.sqrt(sum(a * a for a in axis))
    ux, uy, uz = (a / norm for a in axis)
    theta = math.radians(degrees)
    c = math.cos(theta)
    s = math.sin(theta)
    k = 1.0 - c
    return [
        [c + ux * ux * k, ux * uy * k - uz * s, ux * uz * k + uy * s],
        [uy * ux * k + uz * s, c + uy * uy * k, uy * uz * k - ux * s],
        [uz * ux * k - uy * s, uz * uy * k + ux * s, c + uz * uz * k],
    ]


def _apply_matrix_spr(matrix, point):
    return tuple(
        sum(matrix[i][j] * point[j] for j in range(3)) for i in range(3)
    )


def test_spr_cubic_field_gradient_accuracy_on_kuhn_mesh():
    coords = [0.0, 1.0, 2.0, 3.0, 4.0]
    nodes, tets = _make_kuhn_mesh(coords, coords, coords)
    temps = {nid: _field_cubic_spr(*c) for nid, c in nodes.items()}
    for pt in [(0.0, 2.0, 2.0), (2.0, 2.0, 2.0), (2.0, 0.0, 2.0)]:
        rec = _recover(pt, nodes, tets, temps)
        assert rec["degree"] == 2
        assert rec["gradient_unstable"] is False
        for got, expected in zip(rec["gradient"], _grad_cubic_spr(*pt)):
            assert abs(got - expected) < 0.75


def test_spr_rotated_cubic_field_gradient_accuracy_on_kuhn_mesh():
    coords = [0.0, 1.0, 2.0, 3.0, 4.0]
    nodes, tets = _make_kuhn_mesh(coords, coords, coords)
    rot = _rotation_matrix_spr((1.0, 1.0, 1.0), 37.0)
    temps = {
        nid: _field_cubic_spr(*_apply_matrix_spr(rot, c))
        for nid, c in nodes.items()
    }
    for pt in [(2.0, 2.0, 2.0), (3.0, 3.0, 1.0)]:
        grad_u = _grad_cubic_spr(*_apply_matrix_spr(rot, pt))
        expected = tuple(
            sum(rot[j][i] * grad_u[j] for j in range(3)) for i in range(3)
        )
        rec = _recover(pt, nodes, tets, temps)
        assert rec["degree"] == 2
        assert rec["gradient_unstable"] is False
        for got, want in zip(rec["gradient"], expected):
            assert abs(got - want) < 0.75


def test_spr_graded_mesh_exact_quadratic_gradient():
    coords = [0.0, 0.8, 1.8, 3.2, 5.2]
    nodes, tets = _make_kuhn_mesh(coords, coords, coords)
    temps = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    pt = (1.8, 1.8, 1.8)
    rec = _recover(pt, nodes, tets, temps)
    assert rec["degree"] == 2
    assert rec["node_count"] >= 20
    for got, expected in zip(rec["gradient"], _grad_quad_indep(*pt)):
        assert abs(got - expected) < 1e-9


def test_spr_face_seed_expands_through_face_layers():
    nodes, tets, cold, _hot = _slab_fixture(cells=2, spacing=5.0)
    seed_tags = [
        t["tag"]
        for t in sorted(tets, key=lambda t: t["tag"])
        if set(cold) <= set(t["nodes"][:4])
    ]
    assert seed_tags
    pt = tuple(sum(nodes[nid][q] for nid in cold) / 3.0 for q in range(3))
    temps = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    rec = _recover(pt, nodes, tets, temps, seed_tags=seed_tags)
    assert rec["degree"] == 2
    assert rec["expansions"] >= 1
    assert rec["layer"] >= 2
    assert rec["node_fallback_used"] is False
    for got, expected in zip(rec["gradient"], _grad_quad_indep(*pt)):
        assert abs(got - expected) < 1e-9


def test_spr_cubic_cloud_residual_rejected_without_linear_fallback():
    nodes, tets = _make_cloud((0.0, 0.0, 0.0), scale=1.0)
    temps = {
        nid: c[0] ** 3 + c[1] ** 3 + c[2] ** 3 for nid, c in nodes.items()
    }
    with pytest.raises(ValueError, match="quadratic_residual_rejected") as exc_info:
        _recover((0.0, 0.0, 0.0), nodes, tets, temps)
    assert "linear" not in str(exc_info.value)


def _sin_stability_fixture():
    xs = [float(i) for i in range(-4, 5)]
    nodes, tets = _make_kuhn_mesh(xs, [0.0, 1.0, 2.0], [0.0, 6.0, 12.0])
    temps = {nid: 10.0 * math.sin(0.3 * c[0]) for nid, c in nodes.items()}
    return nodes, tets, temps, (0.0, 1.0, 0.0)


def test_spr_gradient_stable_under_default_tolerance():
    nodes, tets, temps, pt = _sin_stability_fixture()
    rec = _recover(pt, nodes, tets, temps)
    assert rec["degree"] == 2
    assert rec["gradient_unstable"] is False
    assert rec["gradient_instability_count"] == 0


def test_spr_gradient_instability_flagged_with_tight_tolerance(monkeypatch):
    nodes, tets, temps, pt = _sin_stability_fixture()
    monkeypatch.setattr(
        _runner, "_THERMAL_SPR_GRADIENT_STABILITY_TOLERANCE", 1e-9
    )
    rec = _recover(pt, nodes, tets, temps)
    assert rec["degree"] == 2
    assert rec["gradient_unstable"] is True
    assert rec["gradient_instability_count"] >= 1


def test_spr_physical_gradient_scaling_at_large_spacing():
    nodes, tets, _cold, _hot = _slab_fixture(cells=2, spacing=5.0)
    temps = {nid: _field_quad_indep(*c) for nid, c in nodes.items()}
    for pt in [(5.0, 5.0, 5.0), (0.0, 5.0, 5.0), (10.0, 5.0, 5.0)]:
        rec = _recover(pt, nodes, tets, temps)
        assert rec["degree"] == 2
        assert rec["h_local"] > 1.0
        for got, expected in zip(rec["gradient"], _grad_quad_indep(*pt)):
            assert abs(got - expected) < 1e-9
