import os, tempfile


def _w(text):
    p = os.path.join(tempfile.mkdtemp(), "t.frd")
    open(p, "w").write(text)
    return p


def _rec(nid, *vals):
    # Build a CalculiX-style "-1" data record: 10-char node id + 12-char fields.
    return " -1" + str(nid).rjust(10) + "".join(str(v).rjust(12) for v in vals) + "\n"


def test_basic():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (
        " -4  NDTEMP\n"
        " -1         1  300.000000\n"
        " -1         2  350.000000\n"
        " -4  FLUX\n"
        " -1         1   -0.250000    0.000000    0.000000\n"
        " -1         2   -0.250000    0.000000    0.000000\n"
    )
    r = _thermal_parse_frd(_w(frd), [1, 2])
    assert r["temperatures"][1] == 300.0
    assert r["flux"][1]["F1"] == -0.25


def test_reordered():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    ordered = (
        " -4  NDTEMP\n"
        " -1         1  300.000000\n"
        " -1         2  350.000000\n"
        " -4  FLUX\n"
        " -1         1   -0.250000    0.000000    0.000000\n"
        " -1         2   -0.400000    0.100000    0.000000\n"
    )
    reordered = (
        " -4  NDTEMP\n"
        " -1         2  350.000000\n"
        " -1         1  300.000000\n"
        " -4  FLUX\n"
        " -1         2   -0.400000    0.100000    0.000000\n"
        " -1         1   -0.250000    0.000000    0.000000\n"
    )
    base = _thermal_parse_frd(_w(ordered), [1, 2])
    r = _thermal_parse_frd(_w(reordered), [1, 2])
    # Complete equality of both returned mappings, independent of record order.
    assert r == base
    assert r["temperatures"] == {1: 300.0, 2: 350.0}
    assert r["flux"] == {
        1: {"F1": -0.25, "F2": 0.0, "F3": 0.0},
        2: {"F1": -0.4, "F2": 0.1, "F3": 0.0},
    }


def test_missing_ndtemp():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  FLUX\n -1         1   -0.250000    0.000000    0.000000\n"
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_missing_flux():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n -1         1  300.000000\n"
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_missing_node():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n -1         1  300.000000\n -4  FLUX\n -1         1   -0.250000    0.000000    0.000000\n"
    try:
        _thermal_parse_frd(_w(frd), [1, 2])
        assert False
    except ValueError:
        pass


def test_unexpected_node():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (" -4  NDTEMP\n -1         1  300.000000\n -1         9  310.000000\n"
           " -4  FLUX\n -1         1   -0.250000    0.000000    0.000000\n -1         9   -0.250000    0.000000    0.000000\n")
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_duplicate():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (" -4  NDTEMP\n -1         1  300.000000\n -1         1  310.000000\n"
           " -4  FLUX\n -1         1   -0.250000    0.000000    0.000000\n -1         1   -0.260000    0.000000    0.000000\n")
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_nan():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n -1         1  NaN\n -4  FLUX\n -1         1   -0.250000    0.000000    0.000000\n"
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_empty():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    try:
        _thermal_parse_frd(_w(""), [1])
        assert False
    except ValueError:
        pass


def test_deterministic():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n -1         1  300.000000\n -4  FLUX\n -1         1   -0.250000    0.000000    0.000000\n"
    r1 = _thermal_parse_frd(_w(frd), [1])
    r2 = _thermal_parse_frd(_w(frd), [1])
    assert r1 == r2


# ---------------------------------------------------------------------------
# 1. Numeric parsing: D/d exponents, infinity, NaN.
# ---------------------------------------------------------------------------

def test_d_exponent():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n" + _rec(1, "3.0D+02") + " -4  FLUX\n" + _rec(1, "-2.5D-01", "0.0", "0.0")
    r = _thermal_parse_frd(_w(frd), [1])
    assert r["temperatures"][1] == 300.0
    assert r["flux"][1]["F1"] == -0.25


def test_lowercase_d_exponent():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n" + _rec(1, "3.0d+02") + " -4  FLUX\n" + _rec(1, "-2.5d-01", "0.0", "0.0")
    r = _thermal_parse_frd(_w(frd), [1])
    assert r["temperatures"][1] == 300.0
    assert r["flux"][1]["F1"] == -0.25


def test_infinity_rejected():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    for bad in ("Inf", "-Inf", "1E999", "-1E999"):
        frd = " -4  NDTEMP\n" + _rec(1, bad) + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")
        try:
            _thermal_parse_frd(_w(frd), [1])
            assert False, bad
        except ValueError:
            pass


def test_nan_rejected_independently():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n" + _rec(1, "NaN") + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# 2. Record structure.
# ---------------------------------------------------------------------------

def test_truncated_ndtemp_record():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    # Node id present but no value field.
    frd = " -4  NDTEMP\n -1         1\n -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_truncated_flux_record():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    # NDTEMP complete; FLUX record has only one field.
    frd = " -4  NDTEMP\n" + _rec(1, "300.0") + " -4  FLUX\n" + _rec(1, "-0.25")
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_non_integer_node_id_fails_closed():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    # A malformed (non-integer) id record inside NDTEMP is not silently accepted
    # as the expected node 2 -> node 2 is reported missing -> fail closed.
    frd = (
        " -4  NDTEMP\n" + _rec(1, "300.0") + _rec("X", "310.0")
        + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0") + _rec(2, "-0.40", "0.1", "0.0")
    )
    try:
        _thermal_parse_frd(_w(frd), [1, 2])
        assert False
    except ValueError:
        pass


def test_duplicate_ndtemp_block():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (
        " -4  NDTEMP\n" + _rec(1, "300.0")
        + " -4  NDTEMP\n" + _rec(1, "310.0")
        + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")
    )
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_duplicate_flux_block():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (
        " -4  NDTEMP\n" + _rec(1, "300.0")
        + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")
        + " -4  FLUX\n" + _rec(1, "-0.26", "0.0", "0.0")
    )
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError:
        pass


def test_empty_expected_node_ids_rejected():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = " -4  NDTEMP\n" + _rec(1, "300.0") + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")
    try:
        _thermal_parse_frd(_w(frd), [])
        assert False
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# 3. Independent FLUX validation (NDTEMP complete and matching expected).
# ---------------------------------------------------------------------------

def test_missing_flux_node_ndtemp_complete():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (
        " -4  NDTEMP\n" + _rec(1, "300.0") + _rec(2, "350.0")
        + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0")  # node 2 missing in FLUX
    )
    try:
        _thermal_parse_frd(_w(frd), [1, 2])
        assert False
    except ValueError as e:
        assert "FLUX" in str(e), str(e)


def test_unexpected_flux_node_ndtemp_complete():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (
        " -4  NDTEMP\n" + _rec(1, "300.0")
        + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0") + _rec(9, "-0.40", "0.1", "0.0")
    )
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError as e:
        assert "FLUX" in str(e), str(e)


def test_duplicate_flux_node_ndtemp_complete():
    from freecad_mcp.freecad_bridge.runner import _thermal_parse_frd
    frd = (
        " -4  NDTEMP\n" + _rec(1, "300.0")
        + " -4  FLUX\n" + _rec(1, "-0.25", "0.0", "0.0") + _rec(1, "-0.26", "0.0", "0.0")
    )
    try:
        _thermal_parse_frd(_w(frd), [1])
        assert False
    except ValueError as e:
        assert "FLUX" in str(e), str(e)
