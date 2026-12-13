import json
import math
import subprocess
from pathlib import Path

import pytest

from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import FreeCadBridge, find_freecad_executable
from freecad_mcp.freecad_bridge.runner import (
    _thermal_assemble_solve_input,
    _thermal_cross_section_heat_rate,
    _thermal_dc3d10_physical_to_natural,
    _thermal_execute_solver,
    _thermal_midside_residual_within_tolerance,
    _thermal_parse_frd,
    _GMSH_TO_CCX_DC3D10,
)

_DISCOVERED = find_freecad_executable()
_SRC = str(Path(__file__).resolve().parent.parent / "src")

requires_freecad = pytest.mark.skipif(
    _DISCOVERED is None,
    reason="FreeCAD console executable not found (install FreeCAD or set FREECAD_MCP_FREECAD_EXECUTABLE).",
)

_MARKER = "THERMAL_CROSS_SECTION_OK"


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


def _make_linear_tet_field():
    """Create a synthetic mesh with a linear temperature field T = a*x + b*y + c*z + d.

    For a linear field, the DC3D10 interpolation should be exact and the
    gradient constant throughout each element.
    """
    # Single tetrahedron with corners at (0,0,0), (1,0,0), (0,1,0), (0,0,1)
    # ACTUAL Gmsh node order (verified from real MSH):
    # 1: c1, 2: c2, 3: c3, 4: c4, 5: m12, 6: m23, 7: m31, 8: m14, 9: m34, 10: m24
    nodes = {
        1: (0.0, 0.0, 0.0),   # c1
        2: (1.0, 0.0, 0.0),   # c2
        3: (0.0, 1.0, 0.0),   # c3
        4: (0.0, 0.0, 1.0),   # c4
        5: (0.5, 0.0, 0.0),   # m12
        6: (0.5, 0.5, 0.0),   # m23
        7: (0.0, 0.5, 0.0),   # m31
        8: (0.0, 0.0, 0.5),   # m14
        9: (0.0, 0.5, 0.5),   # m34 (actual Gmsh order)
        10: (0.5, 0.0, 0.5),  # m24 (actual Gmsh order)
    }

    # Linear temperature field: T = 10*x + 20*y + 30*z + 100
    # Gradient = (10, 20, 30) everywhere
    def T(x, y, z):
        return 10.0 * x + 20.0 * y + 30.0 * z + 100.0

    temperatures = {nid: T(*coord) for nid, coord in nodes.items()}

    tetrahedra = [{
        "tag": 1,
        "nodes": list(range(1, 11)),  # Gmsh order
    }]

    return nodes, tetrahedra, temperatures, (10.0, 20.0, 30.0)


def _make_quadratic_tet_field():
    """Create a synthetic mesh with a quadratic temperature field.

    T = x^2 + y^2 + z^2 + x*y + y*z + z*x
    Gradient = (2x+y+z, 2y+z+x, 2z+x+y) - varies within element
    """
    # ACTUAL Gmsh node order (verified from real MSH):
    # 1: c1, 2: c2, 3: c3, 4: c4, 5: m12, 6: m23, 7: m31, 8: m14, 9: m34, 10: m24
    nodes = {
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (0.0, 1.0, 0.0),
        4: (0.0, 0.0, 1.0),
        5: (0.5, 0.0, 0.0),
        6: (0.5, 0.5, 0.0),
        7: (0.0, 0.5, 0.0),
        8: (0.0, 0.0, 0.5),
        9: (0.0, 0.5, 0.5),   # m34 (actual Gmsh order)
        10: (0.5, 0.0, 0.5),  # m24 (actual Gmsh order)
    }

    def T(x, y, z):
        return x*x + y*y + z*z + x*y + y*z + z*x

    def grad_T(x, y, z):
        return (2*x + y + z, 2*y + z + x, 2*z + x + y)

    temperatures = {nid: T(*coord) for nid, coord in nodes.items()}

    tetrahedra = [{
        "tag": 1,
        "nodes": list(range(1, 11)),
    }]

    return nodes, tetrahedra, temperatures, grad_T


def _make_two_tetrahedra_shared_face():
    """Two tetrahedra sharing the face (0,0,0)-(1,0,0)-(0,1,0), apexes at z=+1/-1.

    Each tetrahedron is a unit-corner tet; the pair forms a triangular
    bipyramid. Shared-face corners and midside nodes keep single IDs in
    both elements (Gmsh order [c1,c2,c3,c4,m12,m23,m31,m14,m34,m24]).
    Temperature field is the global linear field T = 10x+20y+30z+100, so
    both elements have gradient (10, 20, 30).
    """
    nodes = {
        1: (0.0, 0.0, 0.0),    # shared c1
        2: (1.0, 0.0, 0.0),    # shared c2
        3: (0.0, 1.0, 0.0),    # shared c3
        4: (0.0, 0.0, 1.0),    # upper apex
        5: (0.5, 0.0, 0.0),    # shared m12
        6: (0.5, 0.5, 0.0),    # shared m23
        7: (0.0, 0.5, 0.0),    # shared m31
        8: (0.0, 0.0, 0.5),    # upper m14
        9: (0.0, 0.5, 0.5),    # upper m34
        10: (0.5, 0.0, 0.5),   # upper m24
        11: (0.0, 0.0, -1.0),  # lower apex
        12: (0.0, 0.0, -0.5),  # lower m14
        13: (0.5, 0.0, -0.5),  # lower m24
        14: (0.0, 0.5, -0.5),  # lower m34
    }
    temperatures = {
        nid: 10.0 * x + 20.0 * y + 30.0 * z + 100.0
        for nid, (x, y, z) in nodes.items()
    }
    tetrahedra = [
        {"tag": 1, "nodes": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]},
        # Gmsh order places m34 (14) before m24 (13).
        {"tag": 2, "nodes": [1, 2, 3, 11, 5, 6, 7, 12, 14, 13]},
    ]
    return nodes, tetrahedra, temperatures


def _make_five_tetrahedra_cube_slab():
    """Unit cube [0,1]^3 partitioned into 5 conforming tetrahedra.

    Central tetrahedron on the even-parity corners (1, 3, 6, 8; volume
    1/3) plus one corner tetrahedron at each odd-parity corner with its
    three neighbouring even corners (volume 1/6 each); volumes sum to
    the cube volume 1. Midside nodes lie at edge midpoints and are
    shared by ID wherever tetrahedra share a corner pair. Temperature
    field is the global linear field T = 10x+20y+30z+100.
    """
    corners = {
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (1.0, 1.0, 0.0),
        4: (0.0, 1.0, 0.0),
        5: (0.0, 0.0, 1.0),
        6: (1.0, 0.0, 1.0),
        7: (1.0, 1.0, 1.0),
        8: (0.0, 1.0, 1.0),
    }
    tet_corners = [
        (1, 3, 6, 8),  # central
        (2, 1, 3, 6),  # corner 2 (1,0,0)
        (4, 1, 3, 8),  # corner 4 (0,1,0)
        (5, 1, 6, 8),  # corner 5 (0,0,1)
        (7, 3, 6, 8),  # corner 7 (1,1,1)
    ]
    nodes = dict(corners)
    temperatures = {nid: 10.0 * x + 20.0 * y + 30.0 * z + 100.0
                    for nid, (x, y, z) in corners.items()}
    midside_ids = {}
    next_id = 9

    def _midside(a, b):
        nonlocal next_id
        key = frozenset((a, b))
        if key not in midside_ids:
            ca, cb = corners[a], corners[b]
            coord: tuple[float, float, float] = (
                (ca[0] + cb[0]) * 0.5,
                (ca[1] + cb[1]) * 0.5,
                (ca[2] + cb[2]) * 0.5,
            )
            nodes[next_id] = coord
            temperatures[next_id] = 10.0 * coord[0] + 20.0 * coord[1] + 30.0 * coord[2] + 100.0
            midside_ids[key] = next_id
            next_id += 1
        return midside_ids[key]

    tetrahedra = []
    for tag, (c1, c2, c3, c4) in enumerate(tet_corners, start=1):
        # Gmsh order: [c1,c2,c3,c4, m12,m23,m31,m14,m34,m24]
        gmsh_nodes = [
            c1, c2, c3, c4,
            _midside(c1, c2), _midside(c2, c3), _midside(c3, c1),
            _midside(c1, c4), _midside(c3, c4), _midside(c2, c4),
        ]
        tetrahedra.append({"tag": tag, "nodes": gmsh_nodes})
    return nodes, tetrahedra, temperatures


class TestCrossSectionHeatRate:
    """Tests for _thermal_cross_section_heat_rate."""

    def test_invalid_inputs(self):
        """Validate input checking."""
        nodes = {1: (0.0, 0.0, 0.0)}
        tetrahedra = [{"tag": 1, "nodes": [1]}]  # only 1 node, not 10
        temperatures = {1: 100.0}
        with pytest.raises(ValueError, match="tetrahedron 1 must have exactly 10 nodes"):
            _thermal_cross_section_heat_rate(
                nodes, tetrahedra, temperatures, 1.0, (0, 0, 0), (1, 0, 0)
            )

    def test_linear_field_exact_gradient(self):
        """Linear temperature field should yield exact constant gradient."""
        nodes, tets, temps, exact_grad = _make_linear_tet_field()

        # Plane X = 0.5 (cuts through the tet)
        plane_origin = (0.5, 0.0, 0.0)
        plane_normal = (1.0, 0.0, 0.0)
        conductivity = 1.0

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps, conductivity, plane_origin, plane_normal
        )

        # For linear field T = 10*x + 20*y + 30*z + 100, grad = (10, 20, 30)
        # q = -k * grad = (-10, -20, -30)
        # q·n = -10 (for n=(1,0,0))
        # Section is a triangle in the tet at x=0.5
        # The intersection is a triangle with vertices at:
        # (0.5, 0, 0), (0.5, 0.5, 0), (0.5, 0, 0.5)
        # Area = 0.5 * |(0,0.5,0) x (0,0,0.5)| = 0.5 * 0.25 = 0.125
        # Q = q·n * A = -10 * 0.125 = -1.25

        assert result["intersected_elements"] == 1
        assert result["intersection_triangles"] == 1
        assert abs(result["section_area"] - 0.125) < 1e-9
        assert abs(result["heat_rate"] - (-1.25)) < 1e-9

    def test_linear_field_reversed_normal(self):
        """Reversed plane normal should flip heat rate sign."""
        nodes, tets, temps, _ = _make_linear_tet_field()

        plane_origin = (0.5, 0.0, 0.0)
        plane_normal = (-1.0, 0.0, 0.0)  # reversed
        conductivity = 1.0

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps, conductivity, plane_origin, plane_normal
        )

        # Same magnitude, opposite sign
        assert result["section_area"] > 0
        assert result["heat_rate"] > 0  # positive because normal is -X

    def test_linear_field_midside_deviation_within_tolerance(self):
        """Small midside temperature deviation within tolerance still uses fast path."""
        nodes, tets, temps, _ = _make_linear_tet_field()

        # Linear field T = 10*x + 20*y + 30*z + 100
        # Corner temps: T1=100, T2=110, T3=120, T4=130 → temp_range=30 K
        # field_tol = max(1e-4, 1e-3 * 30) = 0.03 K
        # Perturb m12 by 0.01 K → well within tolerance
        temps_perturbed = dict(temps)
        temps_perturbed[5] += 0.01  # m12: 105 → 105.01

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps_perturbed, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )

        # Fast path should still be used → same result as unperturbed linear field
        assert abs(result["heat_rate"] - (-1.25)) < 1e-9

    def test_linear_field_midside_deviation_above_tolerance(self):
        """Large midside temperature deviation exceeds tolerance → quadratic path."""
        nodes, tets, temps, _ = _make_linear_tet_field()

        # Perturb m12 by 0.1 K → exceeds tolerance of 0.03 K
        temps_perturbed = dict(temps)
        temps_perturbed[5] += 0.1  # m12: 105 → 105.1

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps_perturbed, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )

        # Quadratic path should give a different result than the fast path
        result_fast = _thermal_cross_section_heat_rate(
            nodes, tets, temps, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )
        assert abs(result["heat_rate"] - result_fast["heat_rate"]) > 1e-9

    def test_midside_deviation_between_old_and_new_threshold(self):
        """Deviation between old (1e-6*range) and new (1e-3*range) thresholds → fast path."""
        nodes, tets, temps, _ = _make_linear_tet_field()

        # Old tolerance: max(1e-8, 1e-6 * 30) = 3e-5 K
        # New tolerance: max(1e-4, 1e-3 * 30) = 0.03 K
        # Deviation of 0.001 K is between them
        temps_perturbed = dict(temps)
        temps_perturbed[5] += 0.001  # m12: 105 → 105.001

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps_perturbed, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )

        # Should use fast path (within new tolerance) → same result as exact linear
        assert abs(result["heat_rate"] - (-1.25)) < 1e-9

    def test_midside_residual_within_tolerance_threshold(self):
        """Residual-vs-tolerance comparison at/around the exact threshold.

        The engineering tolerance itself is unchanged; only a narrow
        floating-point allowance (rel_tol=1e-9, abs_tol=1e-12 K in
        _thermal_midside_residual_within_tolerance) is applied at the
        threshold, e.g. the observed 9.5e-15 K excess over a 0.002 K
        tolerance on a real CalculiX linear-field solve.
        """
        tol = 0.002  # max(1e-4, 1e-3 * 2.0), the real-solver element scale

        # Just below the threshold.
        assert _thermal_midside_residual_within_tolerance(tol * (1.0 - 1e-6), tol)
        # Exactly at the threshold.
        assert _thermal_midside_residual_within_tolerance(tol, tol)
        # Just above, but within the floating-point allowance
        # (excess 1e-12 K < rel allowance 1e-9 * tol = 2e-12 K).
        assert _thermal_midside_residual_within_tolerance(tol * (1.0 + 5e-10), tol)
        assert _thermal_midside_residual_within_tolerance(tol + 9.5e-15, tol)
        # Just above, beyond the allowance (excess 2e-9 K >> 2e-12 K):
        # the allowance must not materially widen the tolerance.
        assert not _thermal_midside_residual_within_tolerance(tol * (1.0 + 1e-6), tol)
        assert not _thermal_midside_residual_within_tolerance(tol + 1e-9, tol)

    def test_midside_deviation_at_tolerance_threshold_uses_fast_path(self):
        """Production classification at exactly the tolerance threshold.

        Corner temperatures give temp_range=30 K, so the threshold is
        max(1e-4, 1e-3 * 30) = 0.03 K. In binary arithmetic the computed
        residual for a 0.03 K perturbation is 0.030000000000001137 K,
        i.e. 1.1e-15 K above the tolerance; it must still classify as
        linear (fast path, heat rate exactly -1.25).
        """
        nodes, tets, temps, _ = _make_linear_tet_field()

        for delta, expect_fast in [(0.029, True), (0.03, True), (0.031, False)]:
            temps_perturbed = dict(temps)
            temps_perturbed[5] += delta  # m12
            result = _thermal_cross_section_heat_rate(
                nodes, tets, temps_perturbed, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
            )
            if expect_fast:
                assert abs(result["heat_rate"] - (-1.25)) < 1e-12, (
                    f"delta={delta} K should use the fast path"
                )
            else:
                assert abs(result["heat_rate"] - (-1.25)) > 1e-9, (
                    f"delta={delta} K should use the quadratic path"
                )

    def test_quadratic_field_gradient_accuracy(self):
        """Quadratic field gradient should be accurate at integration points."""
        nodes, tets, temps, grad_T_fn = _make_quadratic_tet_field()

        # Plane X = 0.5
        plane_origin = (0.5, 0.0, 0.0)
        plane_normal = (1.0, 0.0, 0.0)
        conductivity = 1.0

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps, conductivity, plane_origin, plane_normal
        )

        # For quadratic field, the integration uses 4-point quadrature
        # which is exact for degree-2 polynomials. The heat flux
        # q = -k*grad(T) is linear, so q·n is linear.
        # Integration of linear function over triangle using 4-point rule
        # is exact for linear functions.
        # So the result should be very accurate.

        assert result["intersected_elements"] == 1
        # Exact value: section triangle (0.5,0,0), (0.5,0.5,0), (0.5,0,0.5)
        # has area 0.125 and centroid (0.5, 1/6, 1/6), where
        # grad_x = 2x + y + z = 4/3. With k=1 and n=(1,0,0): Q = -(4/3)*0.125 = -1/6.
        assert abs(result["section_area"] - 0.125) < 1e-12
        assert abs(result["heat_rate"] - (-1.0 / 6.0)) < 1e-12

    def test_quadratic_field_analytical_verification(self):
        """
        Decisive analytical test: straight-sided DC3D10 with known quadratic temperature field.

        Geometry: affine tetrahedron with corners (0,0,0), (1,0,0), (0,1,0), (0,0,1)
        Midside nodes exactly at edge midpoints.

        Temperature field: T = x^2 + 2*y^2 + 3*z^2 + x*y + y*z + z*x
        Gradient: grad(T) = (2x + y + z, 4y + z + x, 6z + x + y)

        This test:
        1. Evaluates computed gradient at multiple points vs analytical gradient
        2. Integrates heat flux across a planar section and compares with analytical integral
        3. Demonstrates that using only 4 corner temps gives wrong result
        4. Verifies changing a midside temperature changes the computed heat rate
        5. Verifies linear path produces same result as quadratic for linear fields
        """
        import math

        # Straight-sided tetrahedron (midside nodes at exact edge midpoints)
        # ACTUAL Gmsh node order: c1,c2,c3,c4,m12,m23,m31,m14,m34,m24
        nodes = {
            1: (0.0, 0.0, 0.0),   # c1
            2: (1.0, 0.0, 0.0),   # c2
            3: (0.0, 1.0, 0.0),   # c3
            4: (0.0, 0.0, 1.0),   # c4
            5: (0.5, 0.0, 0.0),   # m12
            6: (0.5, 0.5, 0.0),   # m23
            7: (0.0, 0.5, 0.0),   # m31
            8: (0.0, 0.0, 0.5),   # m14
            9: (0.0, 0.5, 0.5),   # m34 (Gmsh order)
            10: (0.5, 0.0, 0.5),  # m24 (Gmsh order)
        }

        # Quadratic temperature field
        def T(x, y, z):
            return x*x + 2*y*y + 3*z*z + x*y + y*z + z*x

        def grad_T_analytical(x, y, z):
            return (2*x + y + z, 4*y + z + x, 6*z + x + y)

        temperatures = {nid: T(*coord) for nid, coord in nodes.items()}
        tetrahedra = [{"tag": 1, "nodes": list(range(1, 11))}]
        conductivity = 1.0

        # --- Part 1: Verify gradient at multiple points in the element ---
        # Use internal helper to compute gradient at specific points
        from freecad_mcp.freecad_bridge.runner import _thermal_cross_section_heat_rate

        # We'll test by using cross-sections at different locations
        # Plane X = 0.25, normal (1,0,0)
        # Plane Y = 0.25, normal (0,1,0)
        # Plane Z = 0.25, normal (0,0,1)

        test_planes = [
            ((0.25, 0.0, 0.0), (1.0, 0.0, 0.0)),
            ((0.0, 0.25, 0.0), (0.0, 1.0, 0.0)),
            ((0.0, 0.0, 0.25), (0.0, 0.0, 1.0)),
            ((0.5, 0.0, 0.0), (1.0, 0.0, 0.0)),
            ((0.0, 0.5, 0.0), (0.0, 1.0, 0.0)),
            ((0.0, 0.0, 0.5), (0.0, 0.0, 1.0)),
        ]

        for plane_origin, plane_normal in test_planes:
            result = _thermal_cross_section_heat_rate(
                nodes, tetrahedra, temperatures, conductivity, plane_origin, plane_normal
            )

            # Verify we get a valid intersection
            assert result["intersected_elements"] == 1
            assert result["section_area"] > 0
            assert result["heat_rate"] != 0

            # The heat rate is ∫(-k * grad_T · n) dA
            # We can compute the analytical integral for verification
            # For a plane at x = c, normal (1,0,0):
            # Section is triangle with vertices (c, 0, 0), (c, 1-c, 0), (c, 0, 1-c)
            # Area = 0.5 * (1-c)^2
            # grad_T · n = 2x + y + z = 2c + y + z
            # Integrate over triangle: ∫(2c + y + z) dA
            # At centroid of section: y = (1-c)/3, z = (1-c)/3
            # Midpoint rule (exact for linear): value * area
            # Expected Q = -(2c + y + z) * area = -(2c + 2(1-c)/3) * 0.5*(1-c)^2

            ox, oy, oz = plane_origin
            nx, ny, nz = plane_normal

            if nx != 0:  # X-plane
                c = ox
                # Section vertices in tet: (c,0,0), (c,1-c,0), (c,0,1-c)
                # Triangle in y-z plane
                area = 0.5 * (1 - c) * (1 - c)
                # Centroid of triangle
                y_c = (1 - c) / 3
                z_c = (1 - c) / 3
                grad_n = 2*c + y_c + z_c  # 2x + y + z at centroid
                Q_exact = -grad_n * area
            elif ny != 0:  # Y-plane
                c = oy
                # Section vertices: (0,c,0), (1-c,c,0), (0,c,1-c)
                # Triangle in x-z plane
                area = 0.5 * (1 - c) * (1 - c)
                x_c = (1 - c) / 3
                z_c = (1 - c) / 3
                grad_n = 4*c + z_c + x_c  # 4y + z + x at centroid
                Q_exact = -grad_n * area
            else:  # Z-plane
                c = oz
                # Section vertices: (0,0,c), (1-c,0,c), (0,1-c,c)
                # Triangle in x-y plane
                area = 0.5 * (1 - c) * (1 - c)
                x_c = (1 - c) / 3
                y_c = (1 - c) / 3
                grad_n = 6*c + x_c + y_c  # 6z + x + y at centroid
                Q_exact = -grad_n * area

            # Relative error should be very small (midpoint rule exact for linear integrand)
            rel_error = abs(result["heat_rate"] - Q_exact) / max(abs(Q_exact), 1e-12)
            assert rel_error < 1e-10, f"Plane {plane_origin}/{plane_normal}: got {result['heat_rate']}, expected {Q_exact}, rel_error={rel_error}"

        # --- Part 2: Demonstrate 4-corner-only gives wrong result ---
        # Create temperatures using only corner values (midside = linear interp of corners)
        corner_temps = {1: T(0,0,0), 2: T(1,0,0), 3: T(0,1,0), 4: T(0,0,1)}
        # Linear interpolation at midsides
        T1, T2, T3, T4 = corner_temps[1], corner_temps[2], corner_temps[3], corner_temps[4]
        linear_midside_temps = {
            5: 0.5*T1 + 0.5*T2,  # m12
            6: 0.5*T2 + 0.5*T3,  # m23
            7: 0.5*T3 + 0.5*T1,  # m31
            8: 0.5*T1 + 0.5*T4,  # m14
            10: 0.5*T2 + 0.5*T4, # m24 (Gmsh index 10)
            9: 0.5*T3 + 0.5*T4,  # m34 (Gmsh index 9)
        }
        temps_linear_only = {**corner_temps, **linear_midside_temps}

        # Compute with full quadratic field
        result_quad = _thermal_cross_section_heat_rate(
            nodes, tetrahedra, temperatures, conductivity, (0.5, 0, 0), (1.0, 0.0, 0.0)
        )

        # Compute with linear-only field (should give different result)
        result_lin = _thermal_cross_section_heat_rate(
            nodes, tetrahedra, temps_linear_only, conductivity, (0.5, 0, 0), (1.0, 0.0, 0.0)
        )

        # They MUST be different - quadratic field vs linear field
        assert abs(result_quad["heat_rate"] - result_lin["heat_rate"]) > 1e-9, \
            "Quadratic and linear fields should give different heat rates!"

        # --- Part 3: Regression - changing a midside temperature changes heat rate ---
        # Perturb one midside temperature
        temps_perturbed = dict(temperatures)
        temps_perturbed[5] += 1.0  # Change m12 temperature by 1 degree

        result_perturbed = _thermal_cross_section_heat_rate(
            nodes, tetrahedra, temps_perturbed, conductivity, (0.5, 0, 0), (1.0, 0.0, 0.0)
        )

        # Heat rate MUST change
        assert abs(result_quad["heat_rate"] - result_perturbed["heat_rate"]) > 1e-9, \
            "Changing a midside temperature must change the computed heat rate!"

        # --- Part 4: Linear field test - linear path should match quadratic path ---
        # Use a linear field where both paths should give identical results
        def T_linear(x, y, z):
            return 10.0*x + 20.0*y + 30.0*z + 100.0

        temps_linear_field = {nid: T_linear(*coord) for nid, coord in nodes.items()}

        result_linear_field = _thermal_cross_section_heat_rate(
            nodes, tetrahedra, temps_linear_field, conductivity, (0.5, 0, 0), (1.0, 0.0, 0.0)
        )

        # Analytical result for linear field at x=0.5
        # grad = (10, 20, 30), q = -k*grad = (-10, -20, -30)
        # q·n = -10 (for n=(1,0,0))
        # Section area at x=0.5: 0.5 * 0.5 * 0.5 = 0.125
        # Q = -10 * 0.125 = -1.25
        assert abs(result_linear_field["heat_rate"] - (-1.25)) < 1e-12
        assert abs(result_linear_field["section_area"] - 0.125) < 1e-12

        # Also test with a quadratic field that happens to have linear temperatures
        # (all midside temps = linear interp of corners)
        # This should use the fast path and give same result
        # We already tested this above with temps_linear_only

    def test_no_intersection_all_one_side(self):
        """Plane outside tetrahedron should give zero heat rate."""
        nodes, tets, temps, _ = _make_linear_tet_field()

        # Plane X = 2.0 (outside tet which spans X in [0,1])
        plane_origin = (2.0, 0.0, 0.0)
        plane_normal = (1.0, 0.0, 0.0)
        conductivity = 1.0

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps, conductivity, plane_origin, plane_normal
        )

        assert result["intersected_elements"] == 0
        assert result["intersection_triangles"] == 0
        assert result["section_area"] == 0.0
        assert result["heat_rate"] == 0.0

    def test_tangent_intersection(self):
        """Plane tangent to tetrahedron (touching at vertex/edge) gives zero area."""
        nodes, tets, temps, _ = _make_linear_tet_field()

        # Plane X = 0.0 (touches tet at vertex (0,0,0))
        plane_origin = (0.0, 0.0, 0.0)
        plane_normal = (1.0, 0.0, 0.0)
        conductivity = 1.0

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps, conductivity, plane_origin, plane_normal
        )

        # Tangent intersection should have zero or negligible area
        assert result["section_area"] < 1e-10

    def test_multiple_tetrahedra_no_double_count(self):
        """Two tetrahedra sharing a face: combined section is the sum, no double count.

        The tetrahedra share the x-y face (nodes 1,2,3). Plane X=0.5 cuts
        each in a triangle of area 0.125; the triangles share only the
        edge (0.5,0,0)-(0.5,0.5,0) (zero area) coming from the shared
        face, so together they tile a section of area 0.25 - anything
        more would mean the shared contribution was counted twice.
        With the linear field (gradient (10,20,30), k=1, n=(1,0,0)) each
        triangle contributes -1.25 W, for a combined -2.5 W.
        """
        nodes, tets, temps = _make_two_tetrahedra_shared_face()
        assert len(tets) == 2
        plane_origin = (0.5, 0.0, 0.0)
        plane_normal = (1.0, 0.0, 0.0)

        only_first = _thermal_cross_section_heat_rate(
            nodes, tets[:1], temps, 1.0, plane_origin, plane_normal
        )
        only_second = _thermal_cross_section_heat_rate(
            nodes, tets[1:], temps, 1.0, plane_origin, plane_normal
        )
        combined = _thermal_cross_section_heat_rate(
            nodes, tets, temps, 1.0, plane_origin, plane_normal
        )

        assert combined["intersected_elements"] == 2
        assert combined["intersection_triangles"] == 2
        assert abs(only_first["section_area"] - 0.125) < 1e-12
        assert abs(only_second["section_area"] - 0.125) < 1e-12
        # Combined equals the sum of the individual contributions:
        # the shared-face edge contributes area once (as a measure-zero
        # edge), never twice.
        assert abs(
            combined["section_area"]
            - (only_first["section_area"] + only_second["section_area"])
        ) < 1e-12
        assert abs(combined["section_area"] - 0.25) < 1e-12
        assert abs(
            combined["heat_rate"]
            - (only_first["heat_rate"] + only_second["heat_rate"])
        ) < 1e-12
        assert abs(combined["heat_rate"] - (-2.5)) < 1e-12

    def test_section_area_conservation_slab(self):
        """Multi-tetrahedron slab: section area and heat rate are conserved.

        The unit cube [0,1]^3 is partitioned into 5 tetrahedra (central
        volume 1/3 plus four corner tetrahedra of 1/6 each). Plane
        X=0.5 cuts all 5 elements; their section triangles (central
        quadrilateral = 2 triangles of area 0.25 each, four corner
        triangles of 0.125 each) tile the unit square at X=0.5, so the
        combined section area must equal the analytical slab area 1.0.
        With the linear field (gradient (10,20,30)), k=1 and
        n=(1,0,0), the analytical heat rate is Q = -k * 10 * 1.0 = -10 W,
        assembled here from the combined contributions of all 5
        tetrahedra - not from any single element.
        """
        nodes, tets, temps = _make_five_tetrahedra_cube_slab()
        assert len(tets) == 5
        plane_origin = (0.5, 0.0, 0.0)
        plane_normal = (1.0, 0.0, 0.0)

        result = _thermal_cross_section_heat_rate(
            nodes, tets, temps, 1.0, plane_origin, plane_normal
        )
        assert result["intersected_elements"] == 5
        assert result["intersection_triangles"] == 6
        assert abs(result["section_area"] - 1.0) < 1e-12
        assert abs(result["heat_rate"] - (-10.0)) < 1e-12

        # Conservation decomposition: the combined result must equal the
        # sum of the five per-element contributions, with no element's
        # section counted twice or dropped.
        individual_area = 0.0
        individual_heat = 0.0
        for tet in tets:
            part = _thermal_cross_section_heat_rate(
                nodes, [tet], temps, 1.0, plane_origin, plane_normal
            )
            individual_area += part["section_area"]
            individual_heat += part["heat_rate"]
        assert abs(individual_area - 1.0) < 1e-12
        assert abs(individual_heat - (-10.0)) < 1e-12
        assert abs(result["section_area"] - individual_area) < 1e-12
        assert abs(result["heat_rate"] - individual_heat) < 1e-12

    def test_deterministic_results(self):
        """Same input should produce same output across multiple calls."""
        nodes, tets, temps, _ = _make_linear_tet_field()
        r1 = _thermal_cross_section_heat_rate(
            nodes, tets, temps, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )
        r2 = _thermal_cross_section_heat_rate(
            nodes, tets, temps, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )
        assert r1["heat_rate"] == r2["heat_rate"]
        assert r1["section_area"] == r2["section_area"]

    def test_element_order_independence(self):
        """Reordering elements should not change the result."""
        nodes, tets, temps = _make_two_tetrahedra_shared_face()
        r1 = _thermal_cross_section_heat_rate(
            nodes, tets, temps, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )
        r2 = _thermal_cross_section_heat_rate(
            nodes, list(reversed(tets)), temps, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)
        )
        assert r1["intersected_elements"] == 2
        assert abs(r1["heat_rate"] - r2["heat_rate"]) < 1e-12
        assert abs(r1["section_area"] - r2["section_area"]) < 1e-12


@requires_freecad
def test_real_calculix_cross_section_heat_rate(tmp_path):
    """
    Real CalculiX 2.22 thermal cross-section heat-rate benchmark.

    Analytical: 1D slab, k=0.05 W/(mm·K), A=100 mm², ΔT=50 K, L=10 mm
    Q = k * A * ΔT / L = 0.05 * 100 * 50 / 10 = 25.0 W

    Cross-section at X=5 mm (mid-plane), normal = (1, 0, 0).
    Heat flows from hot (X=10) to cold (X=0), i.e., in -X direction.
    Plane normal (1,0,0) gives Q = ∫ q·n dA where q = -k*grad(T).
    Since heat flows in -X, q_x < 0, q·n = q_x < 0, so Q < 0.
    Expected Q = -25.0 W.
    """
    workspace = _build_slab_record(tmp_path)

    body = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from freecad_mcp.freecad_bridge.runner import (\n"
        "    _thermal_assemble_solve_input,\n"
        "    _thermal_execute_solver,\n"
        "    _thermal_parse_frd,\n"
        "    _thermal_cross_section_heat_rate,\n"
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
        "assert sol['solver_return_code'] >= 0, sol\n"
        "\n"
        "# Parse FRD (temperatures keyed by actual mesh node IDs)\n"
        "expected_nodes = sorted(asm['mesh']['nodes'].keys())\n"
        "frd_res = _thermal_parse_frd(sol['frd_path'], expected_nodes)\n"
        "temperatures = frd_res['temperatures']\n"
        "\n"
        "# Mesh data\n"
        "nodes = asm['mesh']['nodes']\n"
        "tetrahedra = asm['mesh']['tetrahedra']\n"
        "conductivity = record['conductivity']\n"
        "\n"
        "# Cross-section at X=5 mm (mid-plane), normal = (1, 0, 0)\n"
        "plane_origin = (5.0, 0.0, 0.0)\n"
        "plane_normal = (1.0, 0.0, 0.0)\n"
        "\n"
        "# Compute cross-section heat rate\n"
        "cs = _thermal_cross_section_heat_rate(\n"
        "    nodes, tetrahedra, temperatures, conductivity,\n"
        "    plane_origin, plane_normal\n"
        ")\n"
        "\n"
        "heat_rate = cs['heat_rate']\n"
        "section_area = cs['section_area']\n"
        "intersected = cs['intersected_elements']\n"
        "triangles = cs['intersection_triangles']\n"
        "\n"
        "# Analytical heat rate\n"
        "Q_analytical = 25.0\n"
        "tolerance = 0.05 * Q_analytical  # 5%\n"
        "\n"
        "# Debug output\n"
        "print('heat_rate=' + str(round(heat_rate, 4)) + ' W', flush=True)\n"
        "print('section_area=' + str(round(section_area, 4)) + ' mm2', flush=True)\n"
        "print('intersected_elements=' + str(intersected), flush=True)\n"
        "print('intersection_triangles=' + str(triangles), flush=True)\n"
        "print('expected_Q=' + str(-Q_analytical) + ' W', flush=True)\n"
        "rel_error = abs(heat_rate - (-Q_analytical)) / Q_analytical\n"
        "print('rel_error=' + str(round(rel_error * 100, 3)) + '%', flush=True)\n"
        "\n"
        "# Assertions\n"
        "assert section_area > 0, 'section area must be positive'\n"
        "assert abs(section_area - 100.0) <= 0.1, \\\n"
        "    'section area ' + str(section_area) + ' mm2 not within 0.1 mm2 of 100 mm2'\n"
        "assert heat_rate < 0, 'heat rate should be negative for normal (1,0,0): ' + str(heat_rate)\n"
        "assert abs(heat_rate - (-Q_analytical)) <= tolerance, \\\n"
        "    'heat rate ' + str(heat_rate) + ' W not within ' + str(tolerance) + ' W of ' + str(-Q_analytical) + ' W'\n"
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

    if proc.stdout:
        print("STDOUT:", proc.stdout)
    if proc.stderr:
        print("STDERR:", proc.stderr)

    assert proc.returncode == 0 and _MARKER in proc.stdout, (
        proc.stdout + proc.stderr
    )


@requires_freecad
def test_real_solver_linear_field_midside_residual(tmp_path):
    """
    Verify that real CalculiX output for a linear thermal field produces
    midside residuals within the fast-path tolerance.

    Builds a 10x10x10 slab (Face1=cold 300K, Face2=hot 350K, k=0.05) at
    mesh_size=0.4, solves with CalculiX, parses FRD temperatures, and
    checks that every midside node residual against linear interpolation
    of corner temperatures is within max(1e-4, 1e-3 * temp_range).
    """
    workspace = _build_slab_record(tmp_path)

    # Write the inline script to a temp file, then execute via freecadcmd.
    inline_script = r'''
import json
from pathlib import Path
from freecad_mcp.freecad_bridge.runner import (
    _thermal_assemble_solve_input,
    _thermal_execute_solver,
    _thermal_midside_residual_within_tolerance,
    _thermal_parse_frd,
    _GMSH_TO_CCX_DC3D10,
)
workspace = WS_PLACEHOLDER
fem = Path(workspace) / 'fem' / 'doc'
record = json.loads((fem / 'record.json').read_text(encoding='utf-8'))
asm = _thermal_assemble_solve_input(record, workspace)
sol = _thermal_execute_solver(asm['deck'], str(fem), asm['generation'])
assert sol['ok'] is True, sol
assert sol['solver'] == 'calculix'
assert sol['solver_return_code'] >= 0, sol
expected_nodes = sorted(asm['mesh']['nodes'].keys())
frd_res = _thermal_parse_frd(sol['frd_path'], expected_nodes)
temperatures = frd_res['temperatures']
nodes = asm['mesh']['nodes']
tetrahedra = asm['mesh']['tetrahedra']
max_abs_res = 0.0
max_norm_res = 0.0
checked = 0
for tet in tetrahedra:
    tet_nodes_gmsh = tet["nodes"]
    tet_node_tags_ccx = [tet_nodes_gmsh[i] for i in _GMSH_TO_CCX_DC3D10]
    tet_coords_ccx = [nodes[nid] for nid in tet_node_tags_ccx]
    tet_temps_ccx = [temperatures[nid] for nid in tet_node_tags_ccx]
    corners = tet_coords_ccx[:4]
    dists = [c[0] - 5.0 for c in corners]
    pos = sum(1 for d in dists if d > 1e-12)
    neg = sum(1 for d in dists if d < -1e-12)
    if pos == 4 or neg == 4:
        continue
    is_geo_linear = True
    for ((i, j), mid_idx) in [
        ((0, 1), 4), ((1, 2), 5), ((2, 0), 6),
        ((0, 3), 7), ((1, 3), 8), ((2, 3), 9)
    ]:
        pi = corners[i]; pj = corners[j]
        mid_exp = ((pi[0]+pj[0])*0.5, (pi[1]+pj[1])*0.5, (pi[2]+pj[2])*0.5)
        mid_act = tet_coords_ccx[mid_idx]
        dd = ((mid_exp[0]-mid_act[0])**2 + (mid_exp[1]-mid_act[1])**2 +
              (mid_exp[2]-mid_act[2])**2) ** 0.5
        if dd > 1e-9:
            is_geo_linear = False
            break
    if not is_geo_linear:
        continue
    corner_temps = tet_temps_ccx[:4]
    T1, T2, T3, T4 = corner_temps
    temp_range = max(corner_temps) - min(corner_temps)
    if temp_range < 1e-12:
        temp_range = 1.0
    tol = max(1e-4, 1e-3 * temp_range)
    checks = [
        (4, 0.5*T1 + 0.5*T2),
        (5, 0.5*T2 + 0.5*T3),
        (6, 0.5*T3 + 0.5*T1),
        (7, 0.5*T1 + 0.5*T4),
        (8, 0.5*T2 + 0.5*T4),
        (9, 0.5*T3 + 0.5*T4),
    ]
    for mid_idx, T_lin in checks:
        res = abs(tet_temps_ccx[mid_idx] - T_lin)
        max_abs_res = max(max_abs_res, res)
        max_norm_res = max(max_norm_res, res / temp_range)
        checked += 1
        assert _thermal_midside_residual_within_tolerance(res, tol), (
            f"midside residual {res:.6e} K exceeds tolerance {tol:.6e} K "
            f"(excess {res - tol:.6e} K) "
            f"at node tag {tet_node_tags_ccx[mid_idx]}"
        )
print(f"checked={checked} midside nodes")
print(f"max_abs_residual={max_abs_res:.6e} K")
print(f"max_norm_residual={max_norm_res:.6e}")
print("REAL_SOLVER_LINEAR_FIELD_OK")
'''

    code = (
        "import sys; sys.path.insert(0, {_src!r})\n".format(_src=_SRC)
        + inline_script.replace("WS_PLACEHOLDER", repr(workspace))
    )

    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code],
        capture_output=True, text=True, timeout=300, check=False,
    )

    if proc.stdout:
        print("STDOUT:", proc.stdout)
    if proc.stderr:
        print("STDERR:", proc.stderr)

    assert proc.returncode == 0 and "REAL_SOLVER_LINEAR_FIELD_OK" in proc.stdout, (
        proc.stdout + proc.stderr
    )


def _gmsh_tet10_points(corners):
    """10 straight-edge points in Gmsh order [c1..c4, m12, m23, m31, m14, m34, m24]."""
    def mid(i, j):
        a, b = corners[i], corners[j]
        return tuple(0.5 * (a[q] + b[q]) for q in range(3))

    return list(corners) + [mid(0, 1), mid(1, 2), mid(2, 0), mid(0, 3), mid(2, 3), mid(1, 3)]


def _quadratic_field(p):
    x, y, z = p
    return x * x + 2.0 * y * y - z * z + x * y - 0.5 * y * z + 3.0 * x - y + 2.0 * z + 7.0


def _quadratic_field_grad(p):
    x, y, z = p
    return (2.0 * x + y + 3.0, 4.0 * y + x - 0.5 * z - 1.0, -2.0 * z - 0.5 * y + 2.0)


def _make_rotated_tet_field(corners):
    """Single straight DC3D10 tet with the quadratic field sampled at its nodes."""
    pts = _gmsh_tet10_points(corners)
    nodes = {i + 1: p for i, p in enumerate(pts)}
    temps = {i + 1: _quadratic_field(p) for i, p in enumerate(pts)}
    tets = [{"tag": 1, "nodes": list(range(1, 11))}]
    origin = tuple(sum(p[q] for p in corners) / 4.0 for q in range(3))
    nlen = math.sqrt(1.0 + 4.0 + 9.0)
    normal = (1.0 / nlen, 2.0 / nlen, 3.0 / nlen)
    return nodes, tets, temps, origin, normal


def _section_area_and_centroid(corners, origin, normal):
    """Independent section polygon area/centroid from corner-edge crossings."""
    def dist(p):
        return sum((p[q] - origin[q]) * normal[q] for q in range(3))

    pts = []
    for i, j in [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]:
        di, dj = dist(corners[i]), dist(corners[j])
        if di * dj < 0:
            t = di / (di - dj)
            pts.append(tuple(corners[i][q] + t * (corners[j][q] - corners[i][q]) for q in range(3)))

    u = (1.0, 0.0, 0.0)
    d = sum(u[q] * normal[q] for q in range(3))
    u = tuple(u[q] - d * normal[q] for q in range(3))
    ul = math.sqrt(sum(v * v for v in u))
    u = tuple(v / ul for v in u)
    v = (normal[1] * u[2] - normal[2] * u[1],
         normal[2] * u[0] - normal[0] * u[2],
         normal[0] * u[1] - normal[1] * u[0])
    cen = tuple(sum(p[q] for p in pts) / len(pts) for q in range(3))
    pts.sort(key=lambda p: math.atan2(
        sum((p[q] - cen[q]) * v[q] for q in range(3)),
        sum((p[q] - cen[q]) * u[q] for q in range(3))))

    area = 0.0
    weighted = [0.0, 0.0, 0.0]
    for a in range(1, len(pts) - 1):
        p0, p1, p2 = pts[0], pts[a], pts[a + 1]
        e1 = tuple(p1[q] - p0[q] for q in range(3))
        e2 = tuple(p2[q] - p0[q] for q in range(3))
        cr = (e1[1] * e2[2] - e1[2] * e2[1],
              e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0])
        ta = 0.5 * math.sqrt(sum(x * x for x in cr))
        area += ta
        tc = tuple((p0[q] + p1[q] + p2[q]) / 3.0 for q in range(3))
        for q in range(3):
            weighted[q] += ta * tc[q]
    centroid = tuple(weighted[q] / area for q in range(3))
    return area, centroid


def _natural_from_physical(corners, p):
    """Barycentric natural coordinates by Cramer's rule (test-side derivation)."""
    c1 = corners[0]
    a = tuple(corners[1][q] - c1[q] for q in range(3))
    b = tuple(corners[2][q] - c1[q] for q in range(3))
    c = tuple(corners[3][q] - c1[q] for q in range(3))
    r = tuple(p[q] - c1[q] for q in range(3))
    det = (a[0] * (b[1] * c[2] - b[2] * c[1])
           - b[0] * (a[1] * c[2] - a[2] * c[1])
           + c[0] * (a[1] * b[2] - a[2] * b[1]))
    xi = (r[0] * (b[1] * c[2] - b[2] * c[1])
          - b[0] * (r[1] * c[2] - r[2] * c[1])
          + c[0] * (r[1] * b[2] - r[2] * b[1])) / det
    eta = (a[0] * (r[1] * c[2] - r[2] * c[1])
           - r[0] * (a[1] * c[2] - a[2] * c[1])
           + c[0] * (a[1] * r[2] - a[2] * r[1])) / det
    zeta = (a[0] * (b[1] * r[2] - b[2] * r[1])
            - b[0] * (a[1] * r[2] - a[2] * r[1])
            + r[0] * (a[1] * b[2] - a[2] * b[1])) / det
    return xi, eta, zeta


def _tet10_shape_values_ccx(nat):
    """Textbook barycentric DC3D10 shape functions in CCX order (test-side)."""
    xi, eta, zeta = nat
    l1 = 1.0 - xi - eta - zeta
    l2, l3, l4 = xi, eta, zeta
    return [
        l1 * (2.0 * l1 - 1.0),
        l2 * (2.0 * l2 - 1.0),
        l3 * (2.0 * l3 - 1.0),
        l4 * (2.0 * l4 - 1.0),
        4.0 * l1 * l2,
        4.0 * l2 * l3,
        4.0 * l3 * l1,
        4.0 * l1 * l4,
        4.0 * l2 * l4,
        4.0 * l3 * l4,
    ]


def _shape_gradient_fd(corners, ccx_idx, point, h=1e-6):
    """Physical gradient of one CCX shape function by central differences.

    Central differences are exact for these quadratic shape functions
    composed with the affine (straight-element) natural-coordinate map.
    """
    grad = []
    for q in range(3):
        pp = list(point); pp[q] += h
        pm = list(point); pm[q] -= h
        np_ = _tet10_shape_values_ccx(_natural_from_physical(corners, tuple(pp)))[ccx_idx]
        nm_ = _tet10_shape_values_ccx(_natural_from_physical(corners, tuple(pm)))[ccx_idx]
        grad.append((np_ - nm_) / (2.0 * h))
    return tuple(grad)


class TestRotatedQuadraticPath:
    """Independent verification of the quadratic (non-fast-path) gradient.

    Regression context: the production quadratic Jacobian previously had
    its third row built from dz/dxi and dz/deta instead of dx/dzeta and
    dy/dzeta, and the natural-to-physical gradient transform applied the
    inverse transpose instead of the inverse for its row=natural Jacobian
    layout. Both defects are invisible on axis-aligned elements (J = I)
    and are bypassed by the linear fast path, so the pre-existing
    axis-aligned tests passed while a general rotated element produced a
    107% heat-rate error. Expected values below are derived from first
    principles away from the production implementation: for a quadratic
    field the gradient is affine, so its flux integral over a planar
    section equals the gradient at the section centroid times the area.
    """

    ROTATED_CORNERS = [(0.3, -0.2, 0.5), (1.7, 0.4, -0.3), (-0.4, 1.5, 0.8), (0.9, -0.6, 2.1)]

    def _expected_q(self, corners, k):
        _, _, _, origin, normal = _make_rotated_tet_field(corners)
        area, centroid = _section_area_and_centroid(corners, origin, normal)
        g = _quadratic_field_grad(centroid)
        return -k * sum(g[q] * normal[q] for q in range(3)) * area, area

    def test_rotated_tet_quadratic_integration(self):
        """General rotated tet: the former Jacobian defects gave +107% error here."""
        corners = self.ROTATED_CORNERS
        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        k = 0.05
        expected_q, expected_area = self._expected_q(corners, k)
        result = _thermal_cross_section_heat_rate(nodes, tets, temps, k, origin, normal)
        assert result["intersected_elements"] == 1
        assert abs(result["section_area"] - expected_area) < 1e-9 * expected_area
        assert abs(result["heat_rate"] - expected_q) < 1e-9 * abs(expected_q), (
            f"rotated quadratic Q: got {result['heat_rate']}, expected {expected_q}")

    def test_asymmetric_jacobian_transpose_exposed(self):
        """Isolates the inverse vs inverse-transpose defect.

        Corners chosen so the Jacobian rows are d/dxi=(1,0,2),
        d/deta=(5,1,1), d/dzeta=(2,1,3): the incorrect third row
        (dz/dxi, dz/deta, dz/dzeta) = (2,1,3) coincides with the correct
        one, but J is asymmetric, so applying J^{-T} instead of J^{-1}
        is fully exposed (former code: 720% error).
        """
        corners = [(0.0, 0.0, 0.0), (1.0, 0.0, 2.0), (5.0, 1.0, 1.0), (2.0, 1.0, 3.0)]
        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        k = 0.05
        expected_q, expected_area = self._expected_q(corners, k)
        result = _thermal_cross_section_heat_rate(nodes, tets, temps, k, origin, normal)
        assert abs(result["section_area"] - expected_area) < 1e-9 * expected_area
        assert abs(result["heat_rate"] - expected_q) < 1e-9 * abs(expected_q), (
            f"asymmetric-Jacobian Q: got {result['heat_rate']}, expected {expected_q}")

    def test_all_ten_node_sensitivities(self):
        """Every nodal temperature's contribution matches its shape gradient.

        Q is linear in the nodal temperatures; perturbing node a by
        delta changes Q by -k*delta*area*(grad(N_a).n) at the section
        centroid, with grad(N_a) from central finite differences of the
        textbook barycentric shape functions (test-side).
        """
        corners = self.ROTATED_CORNERS
        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        area, centroid = _section_area_and_centroid(corners, origin, normal)
        k = 1.0
        base_q = _thermal_cross_section_heat_rate(
            nodes, tets, temps, k, origin, normal)["heat_rate"]
        # Gmsh->CCX permutation (0,1,2,3,4,5,6,7,9,8) swaps only the last
        # two midsides, so it is its own inverse: gmsh index i holds CCX
        # shape perm[i].
        perm = (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)
        for gmsh_idx in range(10):
            tag = gmsh_idx + 1
            ccx_idx = perm[gmsh_idx]
            grad_n = _shape_gradient_fd(corners, ccx_idx, centroid)
            expected_dq = -k * area * sum(grad_n[q] * normal[q] for q in range(3))
            assert abs(expected_dq) > 1e-6, f"node {tag}: expected sensitivity is negligible"
            perturbed = dict(temps)
            perturbed[tag] += 1.0
            got_dq = _thermal_cross_section_heat_rate(
                nodes, tets, perturbed, k, origin, normal)["heat_rate"] - base_q
            assert abs(got_dq - expected_dq) < 1e-7, (
                f"node {tag} (ccx shape {ccx_idx}): dQ got {got_dq}, expected {expected_dq}")

    def _curved_ccx_coords(self):
        corners = self.ROTATED_CORNERS
        gmsh_pts = _gmsh_tet10_points(corners)
        ccx = [gmsh_pts[i] for i in (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)]
        # Displace CCX m24 (index 8) off its c2-c4 edge midpoint.
        a, b = corners[1], corners[3]
        mid = tuple(0.5 * (a[q] + b[q]) for q in range(3))
        disp = (0.04, -0.02, 0.03)
        ccx[8] = (mid[0] + disp[0], mid[1] + disp[1], mid[2] + disp[2])
        return ccx

    def _curved_point(self, ccx):
        nat = (0.18, 0.27, 0.11)
        shapes = _tet10_shape_values_ccx(nat)
        phys = tuple(sum(shapes[a] * ccx[a][q] for a in range(10)) for q in range(3))
        return nat, phys

    def test_physical_to_natural_converges_on_curved_element(self):
        ccx = self._curved_ccx_coords()
        nat, phys = self._curved_point(ccx)
        recovered = _thermal_dc3d10_physical_to_natural(phys, ccx)
        for got, want in zip(recovered, nat):
            assert abs(got - want) < 1e-9

    def test_physical_to_natural_nonconvergence_raises(self):
        ccx = self._curved_ccx_coords()
        _, phys = self._curved_point(ccx)
        with pytest.raises(ValueError, match="nonconverged"):
            _thermal_dc3d10_physical_to_natural(phys, ccx, max_iter=0)

    def test_physical_to_natural_degenerate_raises(self):
        corners = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.3, 0.4, 0.0)]
        gmsh_pts = _gmsh_tet10_points(corners)
        ccx = [gmsh_pts[i] for i in (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)]
        with pytest.raises(ValueError, match="degenerate"):
            _thermal_dc3d10_physical_to_natural((0.2, 0.2, 0.0), ccx)

    def test_degenerate_element_rejected(self):
        """Zero-volume (coplanar-corner) element must raise, not return a number."""
        corners = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.2, 0.3, 0.0)]
        pts = _gmsh_tet10_points(corners)
        nodes = {i + 1: p for i, p in enumerate(pts)}
        temps = {i + 1: _quadratic_field(p) for i, p in enumerate(pts)}
        tets = [{"tag": 1, "nodes": list(range(1, 11))}]
        with pytest.raises(ValueError, match="degenerate"):
            _thermal_cross_section_heat_rate(
                nodes, tets, temps, 1.0, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0))

    def test_degenerate_section_triangle_rejected(self):
        """A section triangle below the degeneracy threshold must raise."""
        nodes, tets, temps, _ = _make_linear_tet_field()
        with pytest.raises(ValueError, match="degenerate_section_triangle"):
            _thermal_cross_section_heat_rate(
                nodes, tets, temps, 1.0, (1.0 - 1e-8, 0.0, 0.0), (1.0, 0.0, 0.0))

    def test_invalid_and_nonfinite_inputs_rejected(self):
        """Each case must raise ValueError (fail closed, no plausible numbers)."""
        corners = self.ROTATED_CORNERS
        cases = []

        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        bad_nodes = dict(nodes); bad_nodes[5] = (float("nan"), 0.0, 0.0)
        cases.append(("nan_coordinate", (bad_nodes, tets, temps, 0.05, origin, normal)))

        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        bad_temps = dict(temps); bad_temps[3] = float("inf")
        cases.append(("inf_temperature", (nodes, tets, bad_temps, 0.05, origin, normal)))

        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        missing_temps = dict(temps); del missing_temps[7]
        cases.append(("missing_temperature", (nodes, tets, missing_temps, 0.05, origin, normal)))

        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        bad_tets = [{"tag": 1, "nodes": [999] + list(tets[0]["nodes"][1:])}]
        cases.append(("missing_node", (nodes, bad_tets, temps, 0.05, origin, normal)))

        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        cases.append(("inf_plane_origin",
                      (nodes, tets, temps, 0.05, (float("inf"), 0.0, 0.0), normal)))
        cases.append(("nan_plane_origin",
                      (nodes, tets, temps, 0.05, (float("nan"), 0.0, 0.0), normal)))
        cases.append(("nan_normal",
                      (nodes, tets, temps, 0.05, origin, (float("nan"), 0.0, 0.0))))
        cases.append(("zero_normal", (nodes, tets, temps, 0.05, origin, (0.0, 0.0, 0.0))))
        cases.append(("nonunit_normal", (nodes, tets, temps, 0.05, origin, (2.0, 0.0, 0.0))))
        cases.append(("zero_conductivity", (nodes, tets, temps, 0.0, origin, normal)))
        cases.append(("negative_conductivity", (nodes, tets, temps, -0.5, origin, normal)))
        cases.append(("nan_conductivity", (nodes, tets, temps, float("nan"), origin, normal)))

        for name, args in cases:
            try:
                _thermal_cross_section_heat_rate(*args)
            except ValueError:
                pass
            else:
                raise AssertionError(f"case {name} did not raise ValueError")

    def test_curved_element_rejected_when_intersected(self):
        corners = self.ROTATED_CORNERS
        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        # Displace Gmsh m24 node (tag 10) off the c2-c4 edge midpoint.
        moved = dict(nodes)
        x, y, z = nodes[10]
        moved[10] = (x + 0.01, y, z)
        with pytest.raises(ValueError, match="curved_tetrahedron_unsupported"):
            _thermal_cross_section_heat_rate(moved, tets, temps, 0.05, origin, normal)

    def test_curved_element_ignored_when_not_intersected(self):
        """A curved element the plane does not reach contributes nothing (no error)."""
        corners = self.ROTATED_CORNERS
        nodes, tets, temps, origin, normal = _make_rotated_tet_field(corners)
        moved = dict(nodes)
        x, y, z = nodes[10]
        moved[10] = (x + 0.01, y, z)
        far_origin = tuple(origin[q] + 20.0 * normal[q] for q in range(3))
        result = _thermal_cross_section_heat_rate(moved, tets, temps, 0.05, far_origin, normal)
        assert result["section_area"] == 0.0
        assert result["heat_rate"] == 0.0
        assert result["intersected_elements"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
