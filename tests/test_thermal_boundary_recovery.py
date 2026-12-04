"""Real-FreeCAD geometric tests for thermal boundary node-set recovery.

The helpers under test take a live ``Part`` shape, so they must run inside the
configured FreeCAD child process.  This follows the existing integration-test
convention (``freecadcmd -c <code>`` that prints a marker; the parent asserts the
return code and marker), and the same ``sys.path`` bootstrap that
``runner.py`` performs at import time.  Tests are skipped only when FreeCAD is
not discovered -- never because ``Part`` is unavailable in the parent ``.venv``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import freecad_mcp
from freecad_mcp.freecad_bridge import find_freecad_executable

_DISCOVERED = find_freecad_executable()
_SRC = str(Path(freecad_mcp.__file__).parent.parent)

requires_freecad = pytest.mark.skipif(
    _DISCOVERED is None,
    reason="FreeCAD console executable not found (install FreeCAD or set FREECAD_MCP_FREECAD_EXECUTABLE).",
)

_MARKER = "THERMAL_RECOVERY_OK"

_PRELUDE = (
    "import FreeCAD as App\n"
    "import Part\n"
    "from freecad_mcp.freecad_bridge.runner import (\n"
    "    _fem_validate_face,\n"
    "    _thermal_recover_face_nodes,\n"
    "    _thermal_recover_boundary_sets,\n"
    ")\n"
)


def _run(body: str) -> subprocess.CompletedProcess:
    code = f"import sys; sys.path.insert(0, {_SRC!r})\n{_PRELUDE}{body}"
    return subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _assert_ok(proc: subprocess.CompletedProcess) -> None:
    assert proc.returncode == 0 and _MARKER in proc.stdout, (proc.stdout + proc.stderr)


@requires_freecad
def test_axis_aligned_recovery():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "nodes = {}\n"
        "tag = 1\n"
        "cold = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (0.0, y, z); cold.append(tag); tag += 1\n"
        "hot = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (10.0, y, z); hot.append(tag); tag += 1\n"
        "nodes[tag] = (5.0, 5.0, 5.0)\n"
        "s = 10.0\n"
        "g1 = _fem_validate_face(shape, 'Face1', s)\n"
        "g2 = _fem_validate_face(shape, 'Face2', s)\n"
        "c, h = _thermal_recover_boundary_sets(shape, g1, g2, nodes, s)\n"
        "assert c == sorted(cold), c\n"
        "assert h == sorted(hot), h\n"
        "assert set(c).isdisjoint(h)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_rotated_faces_recovery():
    proc = _run(
        "rot = App.Rotation(App.Vector(1, 2, 3), 35.0)\n"
        "shape = Part.makeBox(10, 10, 10)\n"
        "shape.Placement = App.Placement(App.Vector(0, 0, 0), rot)\n"
        "def rv(x, y, z):\n"
        " v = rot.multVec(App.Vector(x, y, z)); return (v.x, v.y, v.z)\n"
        "nodes = {}\n"
        "tag = 1\n"
        "cold = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = rv(0.0, y, z); cold.append(tag); tag += 1\n"
        "hot = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = rv(10.0, y, z); hot.append(tag); tag += 1\n"
        "nodes[tag] = rv(5.0, 5.0, 5.0)\n"
        "s = float(shape.BoundBox.DiagonalLength)\n"
        "g1 = _fem_validate_face(shape, 'Face1', s)\n"
        "g2 = _fem_validate_face(shape, 'Face2', s)\n"
        "c, h = _thermal_recover_boundary_sets(shape, g1, g2, nodes, s)\n"
        "assert c == sorted(cold), c\n"
        "assert h == sorted(hot), h\n"
        "assert set(c).isdisjoint(h)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_reversed_face_orientation():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "nodes = {}\n"
        "tag = 1\n"
        "cold = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (0.0, y, z); cold.append(tag); tag += 1\n"
        "nodes[tag] = (5.0, 5.0, 5.0)\n"
        "s = 10.0\n"
        "sh2 = shape.copy()\n"
        "sh2.reverse()\n"
        "ids = _thermal_recover_face_nodes(sh2, 'Face1', nodes, s)\n"
        "assert ids == sorted(cold), ids\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_non_planar_selector_rejected():
    proc = _run(
        "shape = Part.makeCylinder(5.0, 10.0)\n"
        "assert shape.Faces[0].Surface.TypeId == 'Part::GeomCylinder'\n"
        "try:\n"
        " _thermal_recover_face_nodes(shape, 'Face1', {1: (0.0, 0.0, 0.0)}, 10.0)\n"
        " assert False\n"
        "except ValueError as e:\n"
        " assert 'non_planar' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_invalid_selector_rejected():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "try:\n"
        " _thermal_recover_face_nodes(shape, 'Face999', {1: (0.0, 0.0, 0.0)}, 10.0)\n"
        " assert False\n"
        "except ValueError as e:\n"
        " assert 'invalid_face' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_empty_selector_rejected():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "for sel in ('', '   '):\n"
        " try:\n"
        "  _thermal_recover_face_nodes(shape, sel, {1: (0.0, 0.0, 0.0)}, 10.0)\n"
        "  assert False\n"
        " except ValueError:\n"
        "  pass\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_empty_node_set_rejected():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "try:\n"
        " _thermal_recover_face_nodes(shape, 'Face1', {1: (5.0, 5.0, 5.0)}, 10.0)\n"
        " assert False\n"
        "except ValueError as e:\n"
        " assert 'empty_face_node_set' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_face_identity_mismatch_rejected():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "nodes = {1: (0.0, 0.0, 0.0)}\n"
        "s = 10.0\n"
        "g1 = _fem_validate_face(shape, 'Face1', s)\n"
        "g2 = _fem_validate_face(shape, 'Face2', s)\n"
        "g1['area'] = (g1['area'] or 0.0) + 1000.0\n"
        "try:\n"
        " _thermal_recover_boundary_sets(shape, g1, g2, nodes, s)\n"
        " assert False\n"
        "except ValueError as e:\n"
        " assert 'face_identity_mismatch' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_cold_hot_overlap_rejected():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "nodes = {}\n"
        "tag = 1\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (0.0, y, z); tag += 1\n"
        "s = 10.0\n"
        "g1 = _fem_validate_face(shape, 'Face1', s)\n"
        "try:\n"
        " _thermal_recover_boundary_sets(shape, g1, g1, nodes, s)\n"
        " assert False\n"
        "except ValueError as e:\n"
        " assert 'overlapping' in str(e), str(e)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_deterministic_sorted_ids():
    proc = _run(
        "shape = Part.makeBox(10, 10, 10)\n"
        "nodes = {}\n"
        "tag = 1\n"
        "cold = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (0.0, y, z); cold.append(tag); tag += 1\n"
        "hot = []\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (10.0, y, z); hot.append(tag); tag += 1\n"
        "s = 10.0\n"
        "g1 = _fem_validate_face(shape, 'Face1', s)\n"
        "g2 = _fem_validate_face(shape, 'Face2', s)\n"
        "c1, h1 = _thermal_recover_boundary_sets(shape, g1, g2, nodes, s)\n"
        "c2, h2 = _thermal_recover_boundary_sets(shape, g1, g2, nodes, s)\n"
        "assert c1 == c2 == sorted(c1), (c1, c2)\n"
        "assert h1 == h2 == sorted(h1), (h1, h2)\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)


@requires_freecad
def test_distance_failure_does_not_return_partial_set():
    # A single node's distance evaluation raises while the others succeed.
    # The helper must fail explicitly (face_node_distance_failed) with the
    # original exception preserved as __cause__, never return a partial set.
    proc = _run(
        "import Part\n"
        "_orig_vertex = Part.Vertex\n"
        "def _flaky(*a, **k):\n"
        " if len(a) >= 2 and abs(float(a[1]) - 7.0) < 1e-9:\n"
        "  raise RuntimeError('synthetic distance-evaluation failure')\n"
        " return _orig_vertex(*a, **k)\n"
        "Part.Vertex = _flaky\n"
        "shape = Part.makeBox(10, 10, 10)\n"
        "nodes = {}\n"
        "tag = 1\n"
        "for y in (0.0, 5.0, 10.0):\n"
        " for z in (0.0, 5.0, 10.0):\n"
        "  nodes[tag] = (0.0, y, z); tag += 1\n"
        "# Poison node lies on Face1 (x=0, y=7) but its evaluation raises.\n"
        "nodes[tag] = (0.0, 7.0, 0.0)\n"
        "s = 10.0\n"
        "try:\n"
        " ids = _thermal_recover_face_nodes(shape, 'Face1', nodes, s)\n"
        " raise AssertionError('expected face_node_distance_failed, got ' + repr(ids))\n"
        "except ValueError as e:\n"
        " assert 'face_node_distance_failed' in str(e), str(e)\n"
        " assert e.__cause__ is not None, 'original exception not preserved as cause'\n"
        f"print('{_MARKER}')\n"
    )
    _assert_ok(proc)