import math

MESH = {
    "nodes": {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
               4: (0.0, 0.0, 1.0), 5: (0.5, 0.0, 0.0), 6: (0.0, 0.5, 0.0),
               7: (0.0, 0.0, 0.5), 8: (0.25, 0.25, 0.25), 9: (0.75, 0.25, 0.25),
               10: (0.25, 0.75, 0.25)},
    "tetrahedra": [{"tag": 1, "nodes": list(range(1, 11))}],
}


def test_dc3d10_permutation():
    from freecad_mcp.freecad_bridge.runner import _thermal_dc3d10_ccx_nodes
    gmsh = list(range(1, 11))
    out = _thermal_dc3d10_ccx_nodes(gmsh)
    # Gmsh: [c1,c2,c3,c4,m12,m23,m31,m14,m34,m24] -> CCX: [c1,c2,c3,c4,m12,m23,m31,m14,m24,m34]
    # Swap last two (indices 8<->9): m34<->m24
    assert out == [gmsh[i] for i in (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)]


def test_dc3d10_invalid_length():
    from freecad_mcp.freecad_bridge.runner import _thermal_dc3d10_ccx_nodes
    try:
        _thermal_dc3d10_ccx_nodes([1, 2, 3])
        assert False
    except ValueError:
        pass


def test_thermal_deck_keywords():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    deck = _thermal_generate_deck(MESH, [1, 2], [3, 4], 0.5, 300.0, 350.0)
    for kw in ["*NODE", "*ELEMENT, TYPE=DC3D10, ELSET=EALL", "*MATERIAL, NAME=MAT1",
               "*CONDUCTIVITY", "*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1",
               "*NSET, NSET=COLD", "*NSET, NSET=HOT", "*STEP",
               "*HEAT TRANSFER, STEADY STATE", "*BOUNDARY", "*NODE FILE", "NT",
               "*EL FILE", "HFL", "*END STEP"]:
        assert kw in deck
    for bad in ["*STATIC", "*ELASTIC", "*CLOAD"]:
        assert bad not in deck


def test_thermal_deck_boundary_dof():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    deck = _thermal_generate_deck(MESH, [1, 2], [3, 4], 0.5, 300.0, 350.0)
    assert "COLD, 11, 11, 300.000000" in deck
    assert "HOT, 11, 11, 350.000000" in deck


def test_thermal_deck_deterministic():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    a = _thermal_generate_deck(MESH, [1, 2], [3, 4], 0.5, 300.0, 350.0)
    b = _thermal_generate_deck(MESH, [1, 2], [3, 4], 0.5, 300.0, 350.0)
    assert a == b


def test_thermal_deck_empty_cold():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    try:
        _thermal_generate_deck(MESH, [], [3, 4], 0.5, 300.0, 350.0)
        assert False
    except ValueError:
        pass


def test_thermal_deck_overlap():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    try:
        _thermal_generate_deck(MESH, [1, 2], [2, 3], 0.5, 300.0, 350.0)
        assert False
    except ValueError:
        pass


def test_thermal_deck_unknown_node():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    try:
        _thermal_generate_deck(MESH, [999], [3, 4], 0.5, 300.0, 350.0)
        assert False
    except ValueError:
        pass


def test_thermal_deck_invalid_numeric():
    from freecad_mcp.freecad_bridge.runner import _thermal_generate_deck
    for kw in dict(conductivity=0), dict(conductivity=float("nan")), dict(cold_temperature=0), dict(hot_temperature=float("inf")):
        try:
            _thermal_generate_deck(MESH, [1, 2], [3, 4], kw.get("conductivity", 0.5),
                                  kw.get("cold_temperature", 300.0), kw.get("hot_temperature", 350.0))
            assert False
        except ValueError:
            pass