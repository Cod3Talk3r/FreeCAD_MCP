import os
import tempfile


def _w(text):
    p = os.path.join(tempfile.mkdtemp(), "t.msh")
    open(p, "w").write(text)
    return p


def _msh_header():
    return (
        "$MeshFormat\n"
        "2.2 0 8\n"
        "$EndMeshFormat\n"
    )


def _nodes_block(nodes):
    lines = ["$Nodes", str(len(nodes))]
    for tag, (x, y, z) in sorted(nodes.items()):
        lines.append("%d %.17g %.17g %.17g" % (tag, x, y, z))
    lines.append("$EndNodes")
    return "\n".join(lines) + "\n"


def _elements_block(elements):
    lines = ["$Elements", str(len(elements))]
    for elem in elements:
        lines.append(" ".join(str(v) for v in elem))
    lines.append("$EndElements")
    return "\n".join(lines) + "\n"


def test_valid_type9_grouping():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (0.0, 1.0, 0.0),
        4: (0.5, 0.0, 0.0),
        5: (0.5, 0.5, 0.0),
        6: (0.0, 0.5, 0.0),
    }
    elements = [
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
        [101, 9, 2, 1, 2, 2, 3, 4, 5, 6, 1],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r = _thermal_parse_msh_surface_topology(_w(msh))
    assert r == {(1, 2): [1, 2, 3, 4, 5, 6]}


def test_type8_exclusion():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (0.5, 0.0, 0.0),
    }
    elements = [
        [1, 8, 2, 1, 2, 1, 2, 3],  # type-8 line element
        [2, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],  # type-9 triangle (needs 6 nodes)
    ]
    # Need 6 nodes for type-9
    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    elements = [
        [1, 8, 2, 1, 2, 1, 2, 3],
        [2, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r = _thermal_parse_msh_surface_topology(_w(msh))
    # Only type-9 should be included
    assert r == {(1, 2): [1, 2, 3, 4, 5, 6]}


def test_multiple_physical_elementary_tags():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {i: (float(i), 0.0, 0.0) for i in range(1, 13)}
    elements = [
        [10, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
        [11, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
        [20, 9, 2, 3, 4, 7, 8, 9, 10, 11, 12],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r = _thermal_parse_msh_surface_topology(_w(msh))
    assert r == {
        (1, 2): [1, 2, 3, 4, 5, 6],
        (3, 4): [7, 8, 9, 10, 11, 12],
    }


def test_duplicate_node_ids():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    elements = [
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
        [101, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],  # same nodes
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r = _thermal_parse_msh_surface_topology(_w(msh))
    # Duplicates within and across elements should be deduplicated
    assert r == {(1, 2): [1, 2, 3, 4, 5, 6]}


def test_missing_node_references():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    # Element references node 99 which doesn't exist
    elements = [
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 99],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False, "expected ValueError"
    except ValueError as e:
        assert "missing nodes" in str(e)


def test_malformed_records():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}

    # Missing node count
    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\nnot_a_number\n$EndNodes\n$Elements\n1\n1 9 2 1 2 1 2 3 4 5 6\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "invalid node count" in str(e).lower()

    # Truncated element line (not enough parts)
    msh = _msh_header() + _nodes_block(nodes) + "$Elements\n1\n1 9\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "malformed element" in str(e).lower()

    # Element with fewer than 2 tags
    msh = _msh_header() + _nodes_block(nodes) + "$Elements\n1\n1 9 1 1 1 2 3 4 5 6\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "fewer than 2 tags" in str(e).lower()

    # Type-9 with wrong number of nodes
    msh = _msh_header() + _nodes_block(nodes) + "$Elements\n1\n1 9 2 1 2 1 2 3 4 5\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "expected 6" in str(e).lower()


def test_non_finite_coordinates():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (float("nan"), 0.0, 0.0)}
    elements = [
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "non-finite" in str(e).lower()


def test_empty_type9_groups():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    # Only type-11 tetrahedra (volume elements)
    elements = [
        [1, 11, 2, 1, 2, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r = _thermal_parse_msh_surface_topology(_w(msh))
    # No type-9 elements -> empty result
    assert r == {}


def test_deterministic_output():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {i: (float(i), 0.0, 0.0) for i in range(1, 13)}
    elements = [
        [20, 9, 2, 3, 4, 7, 8, 9, 10, 11, 12],
        [10, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r1 = _thermal_parse_msh_surface_topology(_w(msh))
    r2 = _thermal_parse_msh_surface_topology(_w(msh))
    assert r1 == r2
    # Keys should be sorted by insertion order but values sorted
    assert r1[(1, 2)] == [1, 2, 3, 4, 5, 6]
    assert r1[(3, 4)] == [7, 8, 9, 10, 11, 12]


def test_unsupported_mesh_format():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n4.1 0 8\n$EndMeshFormat\n$Nodes\n1\n1 0 0 0\n$EndNodes\n$Elements\n0\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "unsupported mesh format" in str(e).lower()


def test_missing_nodes_section():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Elements\n0\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "missing $nodes section" in str(e).lower()


def test_missing_elements_section():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n1\n1 0 0 0\n$EndNodes\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "missing $elements section" in str(e).lower()


def test_missing_endnodes():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n1\n1 0 0 0\n$Elements\n0\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "endnodes" in str(e).lower()


def test_missing_endelements():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    # Has elements but missing $EndElements
    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n" + _nodes_block(nodes) + "$Elements\n1\n1 9 2 1 2 1 2 3 4 5 6\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "unexpected end" in str(e).lower()


def test_zero_node_count():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n0\n$EndNodes\n$Elements\n0\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "no nodes" in str(e).lower()


def test_zero_element_count():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n1\n1 0 0 0\n$EndNodes\n$Elements\n0\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "no elements" in str(e).lower()


def test_duplicate_node_id_in_nodes_section():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    msh = "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n2\n1 0 0 0\n1 1 0 0\n$EndNodes\n$Elements\n0\n$EndElements\n"
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "duplicate node id" in str(e).lower()


def test_duplicate_type9_element_id_rejected():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    elements = [
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],  # duplicate element id
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "duplicate element id" in str(e).lower()


def test_duplicate_id_across_element_types_rejected():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    elements = [
        [1, 8, 2, 1, 2, 1, 2, 3],        # type-8 line, id=1
        [1, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],  # type-9 triangle, id=1 (duplicate)
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    try:
        _thermal_parse_msh_surface_topology(_w(msh))
        assert False
    except ValueError as e:
        assert "duplicate element id" in str(e).lower()


def test_distinct_ids_shared_nodes_valid():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_msh_surface_topology

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.5, 0.5, 0.0), 6: (0.0, 0.5, 0.0)}
    elements = [
        [100, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],
        [101, 9, 2, 1, 2, 1, 2, 3, 4, 5, 6],  # distinct id, shared nodes
    ]
    msh = _msh_header() + _nodes_block(nodes) + _elements_block(elements)
    r = _thermal_parse_msh_surface_topology(_w(msh))
    assert r == {(1, 2): [1, 2, 3, 4, 5, 6]}